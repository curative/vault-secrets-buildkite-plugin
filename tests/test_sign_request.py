"""lib/sign-request.py must build the request lib/sign-request-botocore.py builds.

The expected values came from sign-request-botocore.py with botocore 1.33.13,
the version the hook installs, given the same credentials and a clock frozen at
2026-12-07T19:30:00Z. They differ only in User-Agent, which isn't signed.

Run: python3 -m unittest discover -s tests
"""

import base64
import datetime
import importlib.util
import json
import os
import unittest

_path = os.path.join(os.path.dirname(__file__), "..", "lib", "sign-request.py")
_spec = importlib.util.spec_from_file_location("sign_request", _path)
sign_request = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sign_request)

ACCESS_KEY = "AKIDEXAMPLE"
SECRET_KEY = "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY"
NOW = datetime.datetime(2026, 12, 7, 19, 30, 0, tzinfo=datetime.timezone.utc)
SERVER_ID = "vault.infra.curative.com"


def decoded(token):
    fields = sign_request.vault_login_fields(SERVER_ID, ACCESS_KEY, SECRET_KEY, token, NOW)
    return {
        "method": fields["iam_http_request_method"],
        "url": base64.b64decode(fields["iam_request_url"]).decode(),
        "body": base64.b64decode(fields["iam_request_body"]).decode(),
        "headers": json.loads(base64.b64decode(fields["iam_request_headers"])),
    }


class SignRequestMatchesBotocore(unittest.TestCase):
    def test_with_session_token(self):
        request = decoded("FAKE-SESSION-TOKEN")
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["url"], "https://sts.amazonaws.com/")
        self.assertEqual(request["body"], "Action=GetCallerIdentity&Version=2011-06-15")
        self.assertEqual(request["headers"], {
            "Authorization": [
                "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20261207/us-east-1/sts/aws4_request, "
                "SignedHeaders=content-type;host;x-amz-date;x-amz-security-token;x-vault-aws-iam-server-id, "
                "Signature=978ca4290ebe06cbe2da878c0504dd783909bfd6b0e227aab475ba3668a59ee2"
            ],
            "Content-Type": ["application/x-www-form-urlencoded; charset=utf-8"],
            "User-Agent": ["vault-secrets-buildkite-plugin"],
            "X-Amz-Date": ["20261207T193000Z"],
            "X-Amz-Security-Token": ["FAKE-SESSION-TOKEN"],
            "X-Vault-AWS-IAM-Server-ID": [SERVER_ID],
        })

    def test_without_session_token(self):
        headers = decoded(None)["headers"]
        self.assertNotIn("X-Amz-Security-Token", headers)
        self.assertEqual(headers["Authorization"], [
            "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20261207/us-east-1/sts/aws4_request, "
            "SignedHeaders=content-type;host;x-amz-date;x-vault-aws-iam-server-id, "
            "Signature=7790955a4134faf31371b0009faf6b6b84305cb8257a6f1b2c22f5f792c16f9e"
        ])


if __name__ == "__main__":
    unittest.main()
