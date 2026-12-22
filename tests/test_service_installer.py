"""Tests for the installer scripts' environment-value escaping.

Covers both:
  - systemd_escape_env_value() in install_service.sh (systemd unit files)
  - yaml_quote() in install_docker.sh (docker-compose YAML)

Each function is called via bash subprocess, then round-tripped through a
Python re-implementation of the target format's unquoting rules.

Dangerous characters by format:
  systemd: % (specifier expansion), " and \\ (unquoting), spaces (field split)
  YAML single-quoted: ' (only special char; doubled to escape)
"""

import re
import subprocess
import sys

import pytest

# The installers are bash scripts for Linux hosts.
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="bash installer scripts")

SERVICE_SCRIPT = "scripts/setup/install_service.sh"
DOCKER_SCRIPT = "scripts/setup/install_docker.sh"

# ---------------------------------------------------------------------------
# Brutal test strings — shared across both formats
# ---------------------------------------------------------------------------

BRUTAL_STRINGS = [
    # Basic
    ("simple", "hello"),
    ("with_space", "hello world"),
    ("with_spaces", "  hello   world  "),
    # Dollar signs (the original bug report, issue #159)
    ("dollar_mid", "p@ss$word"),
    ("dollar_end", "password$"),
    ("double_dollar", "pa$$word"),
    ("dollar_brace", "pa${HOME}ss"),
    ("dollar_paren", "pa$(whoami)ss"),
    # Percent specifiers (systemd expansion)
    ("percent_n", "pass%nword"),
    ("percent_u", "pass%uword"),
    ("percent_H", "pass%Hword"),
    ("double_percent", "pass%%word"),
    ("percent_at_end", "password%"),
    # Backslashes
    ("single_backslash", r"pass\word"),
    ("double_backslash", "pass\\\\word"),
    ("trailing_backslash", "password\\"),
    ("backslash_n", "pass\\nword"),
    # Quotes
    ("double_quote", 'pass"word'),
    ("single_quote", "pass'word"),
    ("mixed_quotes", """pass"wo'rd"""),
    ("all_quotes", """he said "it's done" """),
    # Combined chaos
    ("kitchen_sink", r"""p@ss$w%ord"with\special'chars"""),
    ("systemd_nightmare", r"%n$HOME\"%u"),
    # Unicode and emoji
    ("emoji", "p@ss\U0001f512word"),
    ("unicode_accents", "p\u00e4ssw\u00f6rd"),
    ("cjk", "\u5bc6\u7801"),
    ("emoji_pile", "\U0001f680\U0001f525\U0001f4a5"),
    # Edge cases
    ("empty", ""),
    ("only_spaces", "   "),
    ("only_percent", "%"),
    ("only_backslash", "\\"),
    ("only_double_quote", '"'),
    ("only_single_quote", "'"),
    ("tab_embedded", "pass\tword"),
    ("very_long", "A" * 1000),
    ("glob_chars", "p*ss?[w]ord"),
    ("shell_pipe", "pass|word&bg"),
    ("semicolon", "pass;word"),
    ("backtick", "pass`whoami`word"),
    ("exclamation", "pass!word"),
    ("hash", "pass#word"),
    ("tilde", "~pass"),
    ("equals", "pass=word"),
    ("colon", "user:pass"),
    # Device paths (serial ports, by-id paths with colons)
    ("serial_simple", "/dev/ttyUSB0"),
    ("serial_acm", "/dev/ttyACM0"),
    ("serial_by_id", "/dev/serial/by-id/usb-Heltec_HT-n5262_F423934AA2AB2A5E-if00"),
    ("serial_colon_in_id", "/dev/serial/by-id/usb-vendor:product-0:0"),
    ("tcp_host", "192.168.1.100"),
    ("ble_address", "AA:BB:CC:DD:EE:FF"),
]


# ---------------------------------------------------------------------------
# systemd helpers
# ---------------------------------------------------------------------------


def _bash_systemd_escape(value: str) -> str:
    """Call systemd_escape_env_value() via bash."""
    result = subprocess.run(
        [
            "bash",
            "-c",
            r"""
systemd_escape_env_value() {
    local v="$1"
    v="${v//\\/\\\\}"
    v="${v//\"/\\\"}"
    v="${v//%/%%}"
    printf '"%s"' "$v"
}
systemd_escape_env_value "$1"
""",
            "--",
            value,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def _systemd_unquote(raw: str) -> str:
    """Re-implement systemd.syntax(7) double-quote unquoting."""
    raw = raw.strip()
    if not raw.startswith('"') or not raw.endswith('"') or len(raw) < 2:
        return raw
    inner = raw[1:-1]
    out: list[str] = []
    i = 0
    while i < len(inner):
        if inner[i] == "\\" and i + 1 < len(inner) and inner[i + 1] in ('"', "\\"):
            out.append(inner[i + 1])
            i += 2
        else:
            out.append(inner[i])
            i += 1
    return "".join(out)


def _systemd_expand_specifiers(value: str) -> str:
    """Expand %% → % and detect leaked single-% specifiers."""
    stripped = value.replace("%%", "")
    if re.search(r"%[a-zA-Z]", stripped):
        return "SPECIFIER_LEAKED"
    return value.replace("%%", "%")


def _systemd_round_trip(value: str) -> str:
    return _systemd_expand_specifiers(_systemd_unquote(_bash_systemd_escape(value)))


# ---------------------------------------------------------------------------
# YAML helpers
# ---------------------------------------------------------------------------


def _bash_yaml_quote(value: str) -> str:
    """Call yaml_quote() via bash."""
    result = subprocess.run(
        [
            "bash",
            "-c",
            r"""
yaml_quote() {
    local value="$1"
    value=${value//\'/\'\'}
    printf "'%s'" "$value"
}
yaml_quote "$1"
""",
            "--",
            value,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def _yaml_unquote_single(raw: str) -> str:
    """YAML single-quoted scalar unquoting: '' → ' inside single quotes."""
    raw = raw.strip()
    if not raw.startswith("'") or not raw.endswith("'") or len(raw) < 2:
        return raw
    return raw[1:-1].replace("''", "'")


def _yaml_round_trip(value: str) -> str:
    return _yaml_unquote_single(_bash_yaml_quote(value))


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestSystemdEscape:
    """All brutal strings survive systemd escape → unquote → specifier round trip."""

    def test_all_strings_round_trip(self):
        failures = []
        for name, value in BRUTAL_STRINGS:
            recovered = _systemd_round_trip(value)
            if recovered != value:
                escaped = _bash_systemd_escape(value)
                failures.append(
                    f"  {name}: input={value!r}  recovered={recovered!r}  escaped={escaped!r}"
                )
        assert not failures, "Systemd round-trip failures:\n" + "\n".join(failures)

    def test_no_specifier_leaks(self):
        failures = []
        for name, value in BRUTAL_STRINGS:
            escaped = _bash_systemd_escape(value)
            unquoted = _systemd_unquote(escaped)
            stripped = unquoted.replace("%%", "")
            leaked = re.findall(r"%[a-zA-Z]", stripped)
            if leaked:
                failures.append(f"  {name}: {leaked} in unquoted={unquoted!r}")
        assert not failures, "Specifier leaks:\n" + "\n".join(failures)

    def test_output_always_double_quoted(self):
        failures = []
        for name, value in BRUTAL_STRINGS:
            escaped = _bash_systemd_escape(value)
            if not (escaped.startswith('"') and escaped.endswith('"')):
                failures.append(f"  {name}: {escaped!r}")
        assert not failures, "Not double-quoted:\n" + "\n".join(failures)

    def test_function_present_in_installer(self):
        with open(SERVICE_SCRIPT) as f:
            content = f.read()
        assert "systemd_escape_env_value()" in content
        assert 'systemd_escape_env_value "$SERIAL_PORT"' in content
        assert 'env_file_value "$AUTH_USERNAME"' in content
        assert 'env_file_value "$AUTH_PASSWORD"' in content


EARLIER_RUN = "# ── the service from an earlier run ─"
WRITES_THEM = "# The service from an earlier run keeps"  # where the installer writes its files


def _between(script: str, start: str, end: str) -> str:
    return script[script.index(start) : script.index(end)]


def _installer(*answers: str, setup: str = "", then: str = "") -> str:
    """Runs the installer's own lines from the bot question on, without installing
    anything: ``then`` is what follows its functions."""
    with open(SERVICE_SCRIPT) as f:
        script = f.read()
    questions = _between(script, "# ── bots ─", EARLIER_RUN)
    functions = _between(script, "systemd_escape_env_value() {", WRITES_THEM)
    given = (
        "set -euo pipefail\n"
        "RED= GREEN= YELLOW= CYAN= BOLD= NC=\n"
        "CURRENT_USER=mesh REPO_DIR=/opt/mesh UVICORN_BIN=/opt/mesh/uvicorn\n"
        "TRANSPORT_CHOICE=1 NEED_DIALOUT=false SECRETS_FILE=/etc/mesh-secrets.env\n"
        "SECRETS_FILE_2=/etc/mesh-secrets-2.env\n"
    )
    return subprocess.run(
        ["bash", "-c", f"{given}{setup}\n{questions}{functions}\n{then}"],
        input="".join(f"{a}\n" for a in answers),
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _unit_for(*answers: str, setup: str = "") -> tuple[str, str, str]:
    """The unit file for these answers, the file with its secrets, and what it said."""
    then = "echo =UNIT=\ngenerate_service_file\necho =SECRETS=\ngenerate_secrets_file\n"
    said, _, rest = _installer(*answers, setup=setup, then=then).partition("=UNIT=\n")
    unit, _, secrets = rest.partition("=SECRETS=\n")
    return unit, secrets, said


FROM_FILE = "EnvironmentFile=/etc/mesh-secrets.env"
BLUETOOTH = 'TRANSPORT_CHOICE=4 BLE_ADDRESS=AA:BB:CC:DD:EE:FF BLE_PIN="$(printf 123456)"'


class TestWhoMayOpenIt:
    """Never open to the network without a login unless that was confirmed."""

    LOCAL = "app.main:app --host 127.0.0.1 --port 8000"
    NETWORK = "app.main:app --host 0.0.0.0 --port 8000"

    def test_the_default_is_this_computer_only(self):
        unit, secrets, _ = _unit_for("", "", "")
        assert self.LOCAL in unit and "0.0.0.0" not in unit
        assert "MESHCORE_DISABLE_BOTS=true" in unit
        assert "EnvironmentFile" not in unit and secrets == ""

    def test_the_network_gets_a_login_by_default_without_bots(self):
        unit, secrets, _ = _unit_for("", "y", "", "", "ada", "", "s3 cret%$")
        assert self.NETWORK in unit and FROM_FILE in unit
        assert 'MESHCORE_BASIC_AUTH_USERNAME="ada"\n' in secrets
        assert 'MESHCORE_BASIC_AUTH_PASSWORD="s3 cret%\\$"\n' in secrets

    def test_a_login_name_that_could_never_sign_in_is_asked_again(self):
        _, secrets, said = _unit_for("", "y", "", "", "ada:b", "", "ada", "pw")
        assert "contain a colon" in said
        assert 'MESHCORE_BASIC_AUTH_USERNAME="ada"\n' in secrets

    @pytest.mark.parametrize("bots", ["n", "y"])
    def test_no_login_needs_a_confirmation(self, bots):
        unit, _, said = _unit_for(bots, "y", "n", "")
        assert self.LOCAL in unit and "0.0.0.0" not in unit and "Warning" in said
        assert ("run their own programs" in said) is (bots == "y")
        unit, secrets, _ = _unit_for(bots, "y", "n", "y")
        assert self.NETWORK in unit and "EnvironmentFile" not in unit and secrets == ""

    def test_a_login_can_be_set_for_this_computer_too(self):
        for answers in (("", "", "y", "ada", "pw"), ("y", "", "", "ada", "pw")):
            unit, secrets, _ = _unit_for(*answers)  # with bots it is the default
            assert self.LOCAL in unit and FROM_FILE in unit
            assert 'MESHCORE_BASIC_AUTH_USERNAME="ada"\n' in secrets


@pytest.mark.parametrize(
    "version,fits",
    [
        ("v20.19.0", True),
        ("v20.18.3", False),
        ("v21.7.3", False),
        ("v22.11.0", False),
        ("v22.12.0", True),
        ("v24.0.1", True),
        ("v18.20.0", False),
        ("unknown", False),
    ],
)
def test_the_node_version_is_one_the_web_pages_build_with(version, fits):
    with open(SERVICE_SCRIPT) as f:
        check = _between(f.read(), "require_node_version() {", "# ── transport selection ─")
    script = f'set -euo pipefail\nRED= NC=\n{check}\nrequire_node_version "$1"\n'
    done = subprocess.run(["bash", "-c", script, "-", version], capture_output=True, text=True)
    assert (done.returncode == 0) is fits
    assert ("20.19+ or 22.12+" in done.stdout) is not fits


class TestSecretsFile:
    """Everybody on the computer can read a unit file and ask systemd for its settings."""

    @pytest.mark.parametrize("setup", ["", BLUETOOTH])
    def test_the_unit_holds_no_secret(self, setup):
        unit, secrets, _ = _unit_for("", "", "y", "ada", "pw-synthetic", setup=setup)
        for text in ("pw-synthetic", "ada", "BASIC_AUTH", "123456", "BLE_PIN"):
            assert text not in unit
        assert unit.count(FROM_FILE) == 1
        assert ('MESHCORE_BLE_PIN="123456"\n' in secrets) is bool(setup)
        assert 'MESHCORE_BASIC_AUTH_PASSWORD="pw-synthetic"\n' in secrets

    def test_a_pin_alone_needs_the_file_too(self):
        unit, secrets, _ = _unit_for("", "", "", setup=BLUETOOTH)
        assert FROM_FILE in unit and "AA:BB:CC:DD:EE:FF" in unit and "123456" not in unit
        assert secrets == 'MESHCORE_BLE_PIN="123456"\n'

    @staticmethod
    def _files(tmp_path):
        """The two secrets files, the unit, and a run that writes them there. ``fails`` is
        the command that does not work when it needs root, at its ``nth`` use."""
        with open(SERVICE_SCRIPT) as f:
            script = f.read()
        write = _between(script, EARLIER_RUN, "# ── python dependencies ─")
        write += _between(script, "# ── systemd service file ─", "# Escape a value for use in")
        write += _between(script, WRITES_THEM, "sudo systemctl enable")
        first, second, unit = (tmp_path / n for n in ("secrets.env", "secrets-2.env", "unit"))
        calls = tmp_path / "calls"

        def run(*answers, fails="", nth=1):
            calls.write_text("")
            setup = (
                f'umask 022; SECRETS_FILE="{first}" SECRETS_FILE_2="{second}" '
                f'SERVICE_FILE="{unit}" SERVICE_NAME=mesh; systemctl() {{ :; }}; '
                f'sudo() {{ echo "$*" >> "{calls}"; if [ "$1" = "{fails}" ] && '
                f'[ "$(grep -c "^$1 " "{calls}")" = {nth} ]; then return 1; fi; "$@"; }}'
            )
            return _installer("", "", *answers, setup=setup, then=write)

        return first, second, unit, run

    def test_only_its_owner_reads_it_and_it_goes_with_the_login(self, tmp_path):
        secrets, second, unit, run = self._files(tmp_path)
        secrets.write_text("from before\n")
        secrets.chmod(0o644)
        run("y", "ada", "pw")
        assert secrets.stat().st_mode & 0o777 == 0o600
        assert secrets.read_text().splitlines() == [
            'MESHCORE_BASIC_AUTH_USERNAME="ada"',
            'MESHCORE_BASIC_AUTH_PASSWORD="pw"',
        ]
        assert f"EnvironmentFile={secrets}" in unit.read_text()
        assert unit.stat().st_mode & 0o777 == 0o644
        run("")
        assert not secrets.exists() and "EnvironmentFile" not in unit.read_text()
        assert not second.exists()

    def test_another_run_takes_the_other_file(self, tmp_path):
        first, second, unit, run = self._files(tmp_path)
        for new, old in ((first, second), (second, first), (first, second)):
            run("y", "ada", f"pw for {new.name}")
            assert f"EnvironmentFile={new}\n" in unit.read_text()
            assert f"pw for {new.name}" in new.read_text() and not old.exists()
            assert new.stat().st_mode & 0o777 == 0o600

    @pytest.mark.parametrize("earlier_runs", [1, 2])  # its login is in the first file or the second
    @pytest.mark.parametrize(
        "answers, fails, nth",
        [
            (("y", "eve", "new-pw"), "install", 1),
            (("y", "eve", "new-pw"), "tee", 1),
            (("y", "eve", "new-pw"), "install", 2),
            (("y", "eve", "new-pw"), "tee", 2),
            (("y", "eve", "new-pw"), "mv", 1),
            (("",), "install", 1),
            (("",), "tee", 1),
            (("",), "mv", 1),
        ],
    )
    def test_a_run_that_stops_leaves_the_service_as_it_was(
        self, tmp_path, earlier_runs, answers, fails, nth
    ):
        """The old unit never starts without its login, nor with half of a new one."""
        first, second, unit, run = self._files(tmp_path)
        for _ in range(earlier_runs):
            run("y", "ada", "old-pw")
        used = (first, second)[earlier_runs - 1]
        before = unit.read_text(), used.read_text()
        assert f"EnvironmentFile={used}\n" in before[0] and "old-pw" in before[1]
        with pytest.raises(subprocess.CalledProcessError):
            run(*answers, fails=fails, nth=nth)
        assert (unit.read_text(), used.read_text()) == before
        run("y", "eve", "new-pw")  # and the next run goes through
        said = unit.read_text()
        now, other = (first, second) if f"{first}\n" in said else (second, first)
        assert "new-pw" not in said and "new-pw" in now.read_text() and not other.exists()

    @pytest.mark.parametrize("answers", [("y", "eve", "new-pw"), ("",)])
    def test_the_old_login_stays_until_systemd_read_the_new_unit(self, tmp_path, answers):
        first, _, _, run = self._files(tmp_path)
        run("y", "ada", "old-pw")
        with pytest.raises(subprocess.CalledProcessError):
            run(*answers, fails="systemctl", nth=3)  # after is-active and stop
        assert (tmp_path / "calls").read_text().splitlines()[-1] == "systemctl daemon-reload"
        assert "old-pw" in first.read_text()

    @pytest.mark.parametrize("why", ["no root", "unreadable"])
    def test_nothing_is_touched_when_the_old_unit_cannot_be_read(self, tmp_path, why):
        """Which file its login is in is not known then: writing could replace that login."""
        first, second, unit, run = self._files(tmp_path)
        run("y", "ada", "old-pw")
        login = first.read_text()
        if why == "unreadable":
            unit.unlink()
            unit.mkdir()
        with pytest.raises(subprocess.CalledProcessError) as stopped:
            run("y", "eve", "new-pw", fails="sh" if why == "no root" else "")
        assert "Nothing was changed" in stopped.value.stdout
        assert first.read_text() == login and not second.exists()
        assert "systemctl" not in (tmp_path / "calls").read_text()  # and it still runs

    def test_the_old_unit_is_read_before_anything_is_changed(self):
        with open(SERVICE_SCRIPT) as f:
            before, _, after = f.read().partition("Nothing was changed")
        for change in (
            "\nuv sync\n",
            "npm run build",
            "mkdir -p",
            "sudo usermod",
            "systemctl stop",
        ):
            assert change not in before and change in after

    def test_every_value_comes_back_as_it_was(self):
        """systemd takes \\, ", $ and ` after a backslash as themselves, and expands nothing."""
        with open(SERVICE_SCRIPT) as f:
            function = _between(f.read(), "env_file_value() {", "# Nothing when there is neither")
        for name, value in BRUTAL_STRINGS:
            line = subprocess.run(
                ["bash", "-c", f'{function}\nenv_file_value "$1"', "--", value],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            assert line[0] == line[-1] == '"', name
            assert not re.search(r'(?<!\\)(\\\\)*["$`]', line[1:-1]), name
            assert re.sub(r'\\(["\\$`])', r"\1", line[1:-1]) == value, name


class TestYamlQuote:
    """All brutal strings survive YAML single-quote escape → unquote round trip."""

    def test_all_strings_round_trip(self):
        failures = []
        for name, value in BRUTAL_STRINGS:
            recovered = _yaml_round_trip(value)
            if recovered != value:
                escaped = _bash_yaml_quote(value)
                failures.append(
                    f"  {name}: input={value!r}  recovered={recovered!r}  escaped={escaped!r}"
                )
        assert not failures, "YAML round-trip failures:\n" + "\n".join(failures)

    def test_output_always_single_quoted(self):
        failures = []
        for name, value in BRUTAL_STRINGS:
            escaped = _bash_yaml_quote(value)
            if not (escaped.startswith("'") and escaped.endswith("'")):
                failures.append(f"  {name}: {escaped!r}")
        assert not failures, "Not single-quoted:\n" + "\n".join(failures)

    def test_function_present_in_installer(self):
        with open(DOCKER_SCRIPT) as f:
            content = f.read()
        assert "yaml_quote()" in content
        assert 'yaml_quote "$BLE_PIN"' in content

    def test_only_the_login_that_counts_is_offered(self):
        """The password login replaces Basic Auth, and it needs HTTPS or localhost."""
        with open(DOCKER_SCRIPT) as f:
            content = f.read()
        assert "MESHCORE_OTHEX_PASSWORD_FILE" in content
        assert "BASIC_AUTH" not in content and "ENABLE_AUTH" not in content
        assert "http://${LOCAL_ACCESS_IP}" not in content
        assert "http://localhost:${APP_PORT}" in content and "ssh -L" in content
