//go:build unix

package main

import "syscall"

// setUmask makes everything the program creates private to its owner. VACUUM INTO creates its
// file itself, and the files are health data.
func setUmask() { syscall.Umask(0o077) }
