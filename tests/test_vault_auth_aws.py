"""vault_auth_aws in lib/shared.sh signs without pip, and stops the job when it can't.

Runs the shell function under set -euo pipefail with stub aws, curl and pip3,
so it needs no network or AWS.

Run: python3 -m unittest discover -s tests
"""

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

PLUGIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
BASH = shutil.which("bash")
JQ = shutil.which("jq")
# The only real tools the hook's login may run, linked into the stub dir so
# PATH holds nothing else: an unusable stub fails the test, it can't fall
# through to a real curl or pip3.
REAL_TOOLS = {"python3": sys.executable, "jq": JQ}
REAL_TOOLS.update((name, shutil.which(name)) for name in ("cat", "sed", "wc"))

STUBS = {
    "aws": """#!/bin/bash
if [ "$1" = "--version" ]; then
  echo "aws-cli/${AWS_STUB_VERSION} Python/3.11.6 Linux/6.1.0 exe/x86_64"
  exit 0
fi
echo "$*" >> "$STUB_LOG.aws"
case "${AWS_STUB:-}" in
  no-credentials) echo "Unable to retrieve credentials: no credentials found" >&2; exit 253 ;;
  too-old) echo "argument subcommand: Invalid choice" >&2; exit 252 ;;
  error) echo "Error when retrieving credentials" >&2; exit 255 ;;
  garbage) echo "not json"; exit 0 ;;
  once) [ "$(wc -l < "$STUB_LOG.aws")" -gt 1 ] || exit 255 ;;
esac
echo '{"Version": 1, "AccessKeyId": "AKIDEXAMPLE", "SecretAccessKey": "secret", "SessionToken": "token"}'
""",
    "curl": """#!/bin/bash
echo "$*" >> "$STUB_LOG.curl"
cat >> "$STUB_LOG.curl"
echo '{"auth": {"client_token": "s.from-vault"}}'
""",
    "pip3": """#!/bin/bash
echo "$*" >> "$STUB_LOG.pip3"
""",
}


@unittest.skipUnless(JQ, "needs jq")
class VaultAuthAws(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.stubs = os.path.join(self.dir, "stubs")
        os.makedirs(self.stubs)
        for name, body in STUBS.items():
            path = os.path.join(self.stubs, name)
            with open(path, "w") as f:
                f.write(body)
            os.chmod(path, stat.S_IRWXU)
        for name, target in REAL_TOOLS.items():
            if target:
                os.symlink(target, os.path.join(self.stubs, name))

    def run_auth(self, aws_stub="", version="2.31.3"):
        """Run vault_auth_aws with the real lib/sign-request.py. Each run logs
        stub calls under its own prefix."""
        self.log = os.path.join(self.dir, "log-%s-%s" % (aws_stub or "ok", version))
        script = ('set -euo pipefail; basedir="$1"; . "$basedir/lib/shared.sh"; '
                  'vault_auth_aws; echo "$VAULT_TOKEN"')
        return subprocess.run(
            [BASH, "-c", script, "bash", PLUGIN],
            env={
                "PATH": self.stubs,
                "HOME": self.dir,
                "STUB_LOG": self.log,
                "AWS_STUB": aws_stub,
                "AWS_STUB_VERSION": version,
                "VAULT_ADDR": "https://vault.example.com",
            },
            capture_output=True,
            text=True,
        )

    def calls(self, stub):
        try:
            with open("%s.%s" % (self.log, stub)) as f:
                return f.read()
        except FileNotFoundError:
            return ""

    def test_signs_with_aws_cli_credentials_and_no_pip(self):
        result = self.run_auth()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "s.from-vault\n")
        self.assertIn("configure export-credentials", self.calls("aws"))
        self.assertIn("--no-cli-auto-prompt", self.calls("aws"))
        self.assertEqual(self.calls("pip3"), "")
        self.assertIn("https://vault.example.com/v1/auth/aws/login", self.calls("curl"))

    def assert_stops(self, result, cause, tries):
        """The job stops before the Vault login, says why, and installs nothing."""
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn(cause, result.stderr)
        self.assertIn(":skull_and_crossbones: Could not sign the Vault login", result.stderr)
        self.assertEqual(self.calls("aws").count("export-credentials"), tries)
        self.assertEqual(self.calls("pip3"), "")
        self.assertEqual(self.calls("curl"), "")

    def test_stops_after_three_tries_when_the_cli_gives_no_credentials(self):
        for aws_stub, cause in (
            ("no-credentials", "the AWS CLI found no AWS credentials, after 3 tries"),
            ("error", "the AWS CLI could not export its credentials (exit 255), after 3 tries"),
            ("garbage", "the AWS CLI's credentials could not be read (JSONDecodeError), after 3 tries"),
        ):
            with self.subTest(aws_stub=aws_stub):
                self.assert_stops(self.run_auth(aws_stub), cause, tries=3)

    def test_stops_at_once_when_the_cli_is_too_old(self):
        for version in ("1.33.13", "2.8.13"):
            with self.subTest(version=version):
                result = self.run_auth("too-old", version)
                self.assert_stops(result, "the AWS CLI on this agent is %s; v2.9 or later is needed" % version, tries=1)

    def test_stops_at_once_when_the_cli_is_missing(self):
        os.remove(os.path.join(self.stubs, "aws"))
        self.assert_stops(self.run_auth(), "the AWS CLI is not installed on this agent", tries=0)

    def test_signs_when_a_later_try_works(self):
        result = self.run_auth("once")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "s.from-vault\n")
        self.assertEqual(self.calls("aws").count("export-credentials"), 2)


if __name__ == "__main__":
    unittest.main()
