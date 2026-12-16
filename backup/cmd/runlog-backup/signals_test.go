//go:build unix

package main

// These tests run the real program as a separate process and send it real signals (Ctrl-C is
// SIGINT, and `docker stop` is SIGTERM), because what they check is what main() does with a
// signal, which a test that calls the commands directly never reaches.
//
// To have a command that is certain to be busy, the test holds the database locked from its own
// connection: the program then waits for the lock, up to five seconds, before it gives up.

import (
	"bytes"
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/deanblackborough/running-training-and-logs/backup/internal/sqldb"
)

// holdLock locks the database so that nothing else can read it, until the returned release is
// called (or the test ends).
func holdLock(t *testing.T, path string) (release func()) {
	t.Helper()
	db, err := sqldb.Open(path, sqldb.ReadWrite)
	if err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()
	conn, err := db.Conn(ctx)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := conn.ExecContext(ctx, "BEGIN EXCLUSIVE"); err != nil {
		t.Fatal(err)
	}
	released := false
	release = func() {
		if released {
			return
		}
		released = true
		_, _ = conn.ExecContext(ctx, "ROLLBACK")
		_ = conn.Close()
		_ = db.Close()
	}
	t.Cleanup(release)
	return release
}

// program is the real program, running.
type program struct {
	cmd  *exec.Cmd
	out  *bytes.Buffer
	done chan *os.ProcessState
}

// start runs the program with these arguments and no environment but the one that makes the test
// binary behave as it.
func start(t *testing.T, args ...string) *program {
	t.Helper()
	p := &program{cmd: exec.Command(os.Args[0], args...), out: &bytes.Buffer{}, done: make(chan *os.ProcessState, 1)}
	p.cmd.Env = []string{runAsProgram + "=1"}
	p.cmd.Stdout, p.cmd.Stderr = p.out, p.out
	if err := p.cmd.Start(); err != nil {
		t.Fatal(err)
	}
	go func() {
		_ = p.cmd.Wait()
		p.done <- p.cmd.ProcessState
	}()
	t.Cleanup(func() { _ = p.cmd.Process.Kill() })
	return p
}

// ended is the way the program ended if it did within `within`.
func (p *program) ended(within time.Duration) (*os.ProcessState, bool) {
	select {
	case state := <-p.done:
		p.done <- state // so it can be asked again
		return state, true
	case <-time.After(within):
		return nil, false
	}
}

func (p *program) signal(t *testing.T, sig syscall.Signal) {
	t.Helper()
	if err := p.cmd.Process.Signal(sig); err != nil {
		t.Fatal(err)
	}
}

// busy starts the program on a locked database, and returns once it must be waiting for the lock.
func busy(t *testing.T, args ...string) (p *program, data, dest string, release func()) {
	t.Helper()
	data = aDataFolder(t)
	dest = filepath.Join(t.TempDir(), "backups")
	release = holdLock(t, filepath.Join(data, "runlog.db"))
	p = start(t, append(args, "--data", data, "--to", dest)...)
	time.Sleep(time.Second)
	if _, finished := p.ended(0); finished {
		t.Fatalf("it ended before the test could signal it, so there was nothing busy to stop:\n%s", p.out)
	}
	return p, data, dest, release
}

func killedBy(state *os.ProcessState, sig syscall.Signal) bool {
	status, ok := state.Sys().(syscall.WaitStatus)
	return ok && status.Signaled() && status.Signal() == sig
}

// The one-off commands stop when they are told to. A backup killed half way is safe: it is written
// under a temporary name and only renamed when it is whole.
func TestACommandThatIsBusyStopsAtOnceOnCtrlCOrDockerStop(t *testing.T) {
	for name, sig := range map[string]syscall.Signal{"Ctrl-C": syscall.SIGINT, "docker stop": syscall.SIGTERM} {
		t.Run(name, func(t *testing.T) {
			p, _, dest, _ := busy(t, "run")

			p.signal(t, sig)

			state, ended := p.ended(2 * time.Second)
			if !ended {
				t.Fatalf("still running 2 seconds after %s: the signal was swallowed\n%s", name, p.out)
			}
			if !killedBy(state, sig) {
				t.Fatalf("it ended, but not because of the signal: %v\n%s", state, p.out)
			}
			if names, _ := filepath.Glob(filepath.Join(dest, "runlog-*.db")); len(names) != 0 {
				t.Fatalf("a backup with a real name was left behind: %v", names)
			}
		})
	}
}

// `schedule` is the exception: the first signal lets a backup that is in progress finish, then
// stops. That is what a stop from Docker should do to a service in the middle of a backup.
func TestScheduleFinishesTheBackupInProgressOnTheFirstSignalThenStopsCleanly(t *testing.T) {
	p, _, dest, release := busy(t, "schedule")

	p.signal(t, syscall.SIGTERM)

	if state, ended := p.ended(700 * time.Millisecond); ended {
		t.Fatalf("it stopped in the middle of the backup (%v):\n%s", state, p.out)
	}
	release() // the backup can finish now

	state, ended := p.ended(10 * time.Second)
	if !ended {
		t.Fatalf("it did not stop after the backup finished:\n%s", p.out)
	}
	if !state.Success() {
		t.Fatalf("it should stop cleanly with exit code 0, not %v:\n%s", state, p.out)
	}
	if names, _ := filepath.Glob(filepath.Join(dest, "runlog-*.db")); len(names) != 1 {
		t.Fatalf("the backup in progress should have finished, found %v:\n%s", names, p.out)
	}
	if !strings.Contains(p.out.String(), "Backed up the database") {
		t.Fatalf("it did not say it made the backup:\n%s", p.out)
	}
}

// A second signal ends it at once, so a backup that is stuck can be stopped from the keyboard.
func TestAScheduleThatIsStuckEndsOnASecondSignal(t *testing.T) {
	p, _, _, _ := busy(t, "schedule")

	p.signal(t, syscall.SIGTERM)
	if state, ended := p.ended(700 * time.Millisecond); ended {
		t.Fatalf("the first signal should let the backup finish, but it ended (%v):\n%s", state, p.out)
	}
	p.signal(t, syscall.SIGTERM)

	state, ended := p.ended(2 * time.Second)
	if !ended {
		t.Fatalf("still running 2 seconds after a second signal:\n%s", p.out)
	}
	if !killedBy(state, syscall.SIGTERM) {
		t.Fatalf("it ended, but not because of the signal: %v\n%s", state, p.out)
	}
}
