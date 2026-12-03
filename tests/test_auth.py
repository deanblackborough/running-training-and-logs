"""The login's plain parts: the password hash, the signed cookie and the guessing throttle."""

import pytest

from runlog.web import auth

GOOD = "correct horse battery staple"  # 28 characters


# ---------------------------------------------------------------- the password rules


@pytest.mark.parametrize("password", ["", "short", "x" * 15])
def test_a_password_under_the_minimum_is_not_allowed(password):
    problem = auth.password_problem(password)
    assert problem is not None and "16 characters" in problem


def test_the_minimum_counts_characters_not_bytes():
    assert auth.password_problem("é" * 16) is None  # 32 bytes, 16 characters
    assert auth.password_problem("é" * 15) is not None


def test_a_password_of_exactly_the_minimum_is_allowed():
    assert auth.password_problem("x" * auth.MIN_PASSWORD_LENGTH) is None


def test_a_huge_password_is_not_allowed():
    assert auth.password_problem("x" * (auth.MAX_PASSWORD_LENGTH + 1)) is not None


# ---------------------------------------------------------------- the hash


def test_the_right_password_checks_and_a_wrong_one_does_not():
    stored = auth.hash_password(GOOD)
    assert auth.check_password(GOOD, stored)
    assert not auth.check_password(GOOD + " ", stored)  # spaces count
    assert not auth.check_password(GOOD.upper(), stored)
    assert not auth.check_password("", stored)


def test_the_hash_does_not_contain_the_password():
    assert GOOD not in auth.hash_password(GOOD)


def test_the_same_password_gives_a_different_hash_each_time():
    assert auth.hash_password(GOOD) != auth.hash_password(GOOD)  # a fresh salt


def test_the_hash_says_how_it_was_made_so_the_settings_can_change_later():
    name, n, r, p, salt, digest = auth.hash_password(GOOD).split("$")
    assert (name, int(n), int(r), int(p)) == ("scrypt", 2**15, 8, 1)


def test_a_hash_made_with_other_settings_still_checks():
    """What makes it safe to raise the cost one day: old hashes keep working."""
    cheap = auth._scrypt(GOOD, b"0123456789abcdef", 2**10, 8, 1)
    stored = f"scrypt$1024$8$1${auth._encode(b'0123456789abcdef')}${auth._encode(cheap)}"
    assert auth.check_password(GOOD, stored)
    assert not auth.check_password("another passphrase!", stored)


@pytest.mark.parametrize(
    "stored",
    [
        "",
        "not a hash",
        "plain$1$2$3$4$5",
        "scrypt$abc$8$1$AAAA$AAAA",  # not numbers
        "scrypt$1000$8$1$AAAA$AAAA",  # n is not a power of two
        "scrypt$1$8$1$AAAA$AAAA",  # n too small
        f"scrypt${2**30}$8$1$AAAA$AAAA",  # asks for far more work than we would ever store
        "scrypt$32768$8$1$not base64!$AAAA",
        "scrypt$32768$8$1$AAAA$AAAA",  # the digest is the wrong length
    ],
)
def test_a_stored_value_that_is_not_one_of_ours_checks_false_and_does_not_crash(stored):
    assert auth.check_password(GOOD, stored) is False


def test_a_password_longer_than_the_limit_is_not_hashed_at_all(monkeypatch):
    stored = auth.hash_password(GOOD)

    def boom(*args, **kwargs):
        raise AssertionError("it should not even try")

    monkeypatch.setattr(auth, "_scrypt", boom)
    assert auth.check_password("x" * (auth.MAX_PASSWORD_LENGTH + 1), stored) is False


# ---------------------------------------------------------------- the signed cookie

KEY = b"k" * 32
NOW = 1_800_000_000


def test_a_fresh_cookie_is_valid_and_lasts_thirty_days():
    value = auth.sign_session(KEY, now=NOW)
    assert auth.SESSION_DAYS == 30
    assert auth.session_is_valid(KEY, value, now=NOW)
    assert auth.session_is_valid(KEY, value, now=NOW + 30 * 86400 - 1)
    assert not auth.session_is_valid(KEY, value, now=NOW + 30 * 86400)


def test_a_cookie_signed_with_another_key_is_not_valid():
    value = auth.sign_session(b"a" * 32, now=NOW)
    assert not auth.session_is_valid(b"b" * 32, value, now=NOW)


def test_changing_the_expiry_breaks_the_signature():
    expires, signature = auth.sign_session(KEY, now=NOW).split(".")
    longer = f"{int(expires) + 86400}.{signature}"
    assert not auth.session_is_valid(KEY, longer, now=NOW)


def test_a_signature_for_a_date_further_ahead_than_we_hand_out_is_refused():
    """Even if someone had the key, a cookie that never expires is not one we made."""
    far = NOW + 10 * 365 * 86400
    value = f"{far}.{auth._mac(KEY, far)}"
    assert not auth.session_is_valid(KEY, value, now=NOW)


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "abc",
        ".",
        "1800000000.",
        ".abcd",
        "1800000000.nothex",
        "1800000000." + "A" * 64,  # upper case hex is not what we write
        "1800000000." + "a" * 63,
        "-1800000000." + "a" * 64,
        "1800000000." + "a" * 64 + ".extra",
        "1" * 40 + "." + "a" * 64,
    ],
)
def test_garbage_is_not_a_valid_cookie_and_does_not_crash(value):
    assert auth.session_is_valid(KEY, value, now=NOW) is False


def test_a_cookie_cannot_be_reused_as_something_else_signed_with_the_same_key():
    """The signature covers a label, so it can't be lifted from one use of the key to another."""
    other = auth.hmac.new(KEY, f"{NOW + 100}".encode(), auth.hashlib.sha256).hexdigest()
    assert not auth.session_is_valid(KEY, f"{NOW + 100}.{other}", now=NOW)


# ---------------------------------------------------------------- the throttle


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def throttle(clock):
    return auth.Throttle(clock=clock)


def test_four_tries_in_a_minute_are_fine(throttle):
    assert [throttle.start_try() for _ in range(4)] == [0, 0, 0, 0]


def test_the_fifth_try_goes_ahead_and_then_everyone_waits_a_minute(throttle, clock):
    assert [throttle.start_try() for _ in range(5)] == [0] * 5
    assert throttle.start_try() == 60.0
    clock.now += 20
    assert throttle.start_try() == 40.0


def test_tries_during_the_pause_do_not_extend_it(throttle, clock):
    for _ in range(5):
        throttle.start_try()
    clock.now += 59
    assert throttle.start_try() == pytest.approx(1.0)
    clock.now += 1.5
    assert throttle.start_try() == 0  # a minute after the fifth, not after the last refused


def test_after_the_pause_the_count_starts_again(throttle, clock):
    for _ in range(5):
        throttle.start_try()
    clock.now += 61
    assert [throttle.start_try() for _ in range(4)] == [0, 0, 0, 0]
    assert throttle.start_try() == 0  # the fifth of the new minute
    assert throttle.start_try() > 0


def test_tries_spread_over_more_than_a_minute_never_add_up(throttle, clock):
    for _ in range(40):
        assert throttle.start_try() == 0
        clock.now += 20  # three a minute


def test_a_right_password_clears_the_count_and_any_pause(throttle, clock):
    for _ in range(4):
        throttle.start_try()
    throttle.clear()
    assert [throttle.start_try() for _ in range(4)] == [0] * 4  # four more are fine

    for _ in range(2):
        throttle.start_try()  # now paused
    assert throttle.start_try() > 0
    throttle.clear()
    assert throttle.start_try() == 0


def test_a_burst_cannot_get_more_than_five_tries_in(throttle):
    """Tries are counted as they start, so twenty at once are not twenty chances to guess."""
    assert sum(1 for _ in range(20) if throttle.start_try() == 0) == 5
