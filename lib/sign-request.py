#!/usr/bin/env python3
# Signs an STS GetCallerIdentity request for Vault's AWS IAM auth method, using
# only the standard library, and prints it as the JSON Vault's login expects.
#
# It needs no pip install. sign-request-botocore.py does the same with
# botocore, which the hook had to download from PyPI on every new agent, so a
# PyPI outage failed the job before it ran (PLAT-16482). The AWS CLI on the
# agent resolves the credentials, through the same provider chain botocore
# uses: environment, shared config, then the instance role.
#
# The request matches what sign-request-botocore.py builds with botocore
# 1.33.13, byte for byte apart from User-Agent, which isn't signed: the global
# endpoint, the us-east-1 scope and the same signed headers.
#
# The hook falls back to the botocore signer whenever this exits non-zero. A
# missing or too-old AWS CLI, or one that finds no credentials, gets a one-line
# message here; anything else fails with a traceback.

import base64
import datetime
import hashlib
import hmac
import json
import subprocess
import sys

HOST = "sts.amazonaws.com"
URL = "https://%s/" % HOST
REGION = "us-east-1"
SERVICE = "sts"
BODY = "Action=GetCallerIdentity&Version=2011-06-15"
CONTENT_TYPE = "application/x-www-form-urlencoded; charset=utf-8"
USER_AGENT = "vault-secrets-buildkite-plugin"


def _hmac(key, msg):
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sign(server_id, access_key, secret_key, session_token, now):
    """Return the signed request's headers, Vault's AWS login form (Go-style:
    name -> [value]). Host is signed but not returned: Vault sets it from the
    URL, as it does for botocore's request."""
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")

    headers = {
        "Content-Type": CONTENT_TYPE,
        "X-Amz-Date": amz_date,
        "X-Vault-AWS-IAM-Server-ID": server_id,
    }
    if session_token:
        headers["X-Amz-Security-Token"] = session_token

    signed = {name.lower(): " ".join(value.split()) for name, value in headers.items()}
    signed["host"] = HOST
    names = sorted(signed)
    signed_headers = ";".join(names)
    canonical_request = "\n".join([
        "POST",
        "/",
        "",
        "".join("%s:%s\n" % (name, signed[name]) for name in names),
        signed_headers,
        _sha256(BODY),
    ])

    scope_parts = [date_stamp, REGION, SERVICE, "aws4_request"]
    scope = "/".join(scope_parts)
    string_to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, _sha256(canonical_request)])
    key = ("AWS4" + secret_key).encode("utf-8")
    for part in scope_parts:
        key = _hmac(key, part)
    signature = _hmac(key, string_to_sign).hex()

    headers["Authorization"] = "AWS4-HMAC-SHA256 Credential=%s/%s, SignedHeaders=%s, Signature=%s" % (
        access_key, scope, signed_headers, signature)
    headers["User-Agent"] = USER_AGENT
    return {name: [value] for name, value in headers.items()}


def vault_login_fields(server_id, access_key, secret_key, session_token, now):
    def b64(text):
        return base64.b64encode(text.encode("utf-8")).decode("utf-8")

    headers = sign(server_id, access_key, secret_key, session_token, now)
    return {
        "iam_http_request_method": "POST",
        "iam_request_url": b64(URL),
        "iam_request_body": b64(BODY),
        "iam_request_headers": b64(json.dumps(headers)),
    }


def aws_cli_credentials():
    """The credentials the AWS CLI resolves, as (access key, secret key, session
    token or None). `export-credentials` is AWS CLI v2.9+. Auto-prompt, if an
    agent's config turns it on, would fail it without a terminal."""
    output = subprocess.run(
        ["aws", "configure", "export-credentials", "--format", "process", "--no-cli-auto-prompt"],
        stdout=subprocess.PIPE,
        check=True,
    ).stdout
    creds = json.loads(output)
    return creds["AccessKeyId"], creds["SecretAccessKey"], creds.get("SessionToken")


if __name__ == "__main__":
    try:
        access_key, secret_key, session_token = aws_cli_credentials()
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError) as e:
        print("sign-request.py: no credentials from the AWS CLI (%s)" % type(e).__name__, file=sys.stderr)
        sys.exit(1)
    now = datetime.datetime.now(datetime.timezone.utc)
    print(json.dumps(vault_login_fields(sys.argv[1], access_key, secret_key, session_token, now)))
