#!/usr/bin/env python3
# Signs an STS GetCallerIdentity request for Vault's AWS IAM auth method, using
# only the standard library, and prints it as the JSON Vault's login expects.
#
# It needs no pip install. The AWS CLI (v2.9 or later) on the agent resolves the
# credentials: environment, shared config, then the instance role.
#
# The request matches what botocore 1.33.13 builds, byte for byte apart from
# User-Agent, which isn't signed: the global endpoint, the us-east-1 scope and
# the same signed headers.
#
# When the CLI can't give credentials, this prints a one-line cause and exits
# non-zero, and the hook stops the job.

import base64
import datetime
import hashlib
import hmac
import json
import re
import subprocess
import sys
import time

HOST = "sts.amazonaws.com"
URL = "https://%s/" % HOST
REGION = "us-east-1"
SERVICE = "sts"
BODY = "Action=GetCallerIdentity&Version=2011-06-15"
CONTENT_TYPE = "application/x-www-form-urlencoded; charset=utf-8"
USER_AGENT = "vault-secrets-buildkite-plugin"
CLI_ATTEMPTS = 3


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


class NoCredentials(Exception):
    """The AWS CLI gave no credentials. The message says why, and never holds
    the CLI's output, which could contain them."""


def aws_cli_too_old():
    """The installed AWS CLI's version if it is older than v2.9, which added
    `export-credentials`, else None."""
    result = subprocess.run(["aws", "--version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    match = re.search(rb"aws-cli/((\d+)\.(\d+)\S*)", result.stdout)
    if match and (int(match.group(2)), int(match.group(3))) < (2, 9):
        return match.group(1).decode()
    return None


def read_aws_cli_credentials():
    """The credentials the AWS CLI resolves, as (access key, secret key, session
    token or None). Auto-prompt, if an agent's config turns it on, would fail
    the CLI without a terminal."""
    output = subprocess.run(
        ["aws", "configure", "export-credentials", "--format", "process", "--no-cli-auto-prompt"],
        stdout=subprocess.PIPE,
        check=True,
    ).stdout
    creds = json.loads(output)
    return creds["AccessKeyId"], creds["SecretAccessKey"], creds.get("SessionToken")


def aws_cli_credentials():
    """read_aws_cli_credentials, tried up to CLI_ATTEMPTS times with a short
    pause, since the instance role's credentials come from a service that can
    be briefly slow. A missing or too-old CLI stops at once: waiting can't fix
    it. Raises NoCredentials."""
    for attempt in range(1, CLI_ATTEMPTS + 1):
        try:
            return read_aws_cli_credentials()
        except FileNotFoundError:
            raise NoCredentials("the AWS CLI is not installed on this agent; v2.9 or later is needed") from None
        except subprocess.CalledProcessError as e:
            version = aws_cli_too_old()
            if version:
                raise NoCredentials("the AWS CLI on this agent is %s; v2.9 or later is needed" % version) from None
            # 253 is the CLI's exit code for a configuration with no usable credentials.
            cause = ("the AWS CLI found no AWS credentials" if e.returncode == 253
                     else "the AWS CLI could not export its credentials (exit %d)" % e.returncode)
        except (OSError, ValueError, KeyError, TypeError) as e:
            cause = "the AWS CLI's credentials could not be read (%s)" % type(e).__name__
        if attempt < CLI_ATTEMPTS:
            print("sign-request.py: %s; trying again" % cause, file=sys.stderr)
            time.sleep(attempt)
    raise NoCredentials("%s, after %d tries" % (cause, CLI_ATTEMPTS))


if __name__ == "__main__":
    try:
        access_key, secret_key, session_token = aws_cli_credentials()
    except NoCredentials as e:
        print("sign-request.py: %s" % e, file=sys.stderr)
        sys.exit(1)
    now = datetime.datetime.now(datetime.timezone.utc)
    print(json.dumps(vault_login_fields(sys.argv[1], access_key, secret_key, session_token, now)))
