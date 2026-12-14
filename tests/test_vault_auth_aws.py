"""vault_auth_aws in lib/shared.sh signs without pip, and falls back to botocore.

Runs the shell function under set -euo pipefail with stub aws, curl and pip3,
and a stub botocore signer, so it needs no network, AWS or botocore.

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
# through to a real curl or pip3. flock is optional, as in the hook.
REAL_TOOLS = {"python3": sys.executable, "jq": JQ}
REAL_TOOLS.update((name, shutil.which(name)) for name in ("cat", "sed", "touch", "flock"))

STUBS = {
    "aws": """#!/bin/bash
echo "$*" >> "$STUB_LOG.aws"
case "${AWS_STUB:-}" in
  fail) echo "Unable to locate credentials" >&2; exit 253 ;;
  garbage) echo "not json"; exit 0 ;;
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
    "sign-request-botocore.py": """import json
print(json.dumps({"iam_request_url": "botocore", "iam_request_body": "botocore", "iam_request_headers": "botocore"}))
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

    def run_auth(self, aws_stub=""):
        """Run vault_auth_aws with the real lib/sign-request.py and the stub
        botocore signer. Each run logs stub calls under its own prefix."""
        self.log = os.path.join(self.dir, "log-" + (aws_stub or "ok"))
        script = ('set -euo pipefail; basedir="$1"; . "$basedir/lib/shared.sh"; '
                  'SIGN_REQUEST_BOTOCORE_FILE_PATH="$2"; vault_auth_aws; echo "$VAULT_TOKEN"')
        return subprocess.run(
            [BASH, "-c", script, "bash", PLUGIN, os.path.join(self.stubs, "sign-request-botocore.py")],
            env={
                "PATH": self.stubs,
                "HOME": self.dir,
                "STUB_LOG": self.log,
                "AWS_STUB": aws_stub,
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
        self.assertNotIn("botocore", self.calls("curl"))

    def test_falls_back_to_botocore_when_the_cli_fails(self):
        for aws_stub in ("fail", "garbage"):
            with self.subTest(aws_stub=aws_stub):
                result = self.run_auth(aws_stub)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "s.from-vault\n")
                self.assertIn(":warning:", result.stderr)
                self.assertRegex(self.calls("pip3"), r"^install boto3")
                self.assertIn('"iam_request_headers": "botocore"', self.calls("curl"))


if __name__ == "__main__":
    unittest.main()
