#!/usr/bin/env bash
# Checks that the plugin never exposes the Vault token or the AWS login request.
#
# A value in a command's argv shows up in process listings (`ps`) on the agent
# and can end up in logs. The plugin should:
# - pass the token to docker as `--env VAULT_TOKEN` with no value, so docker
#   copies it from its own environment;
# - run the vault container with `--rm`, so its config (which holds the token)
#   is gone as soon as it exits;
# - send the AWS-signed login request to curl on stdin (`--data-binary @-`), so
#   the signed headers, which include the instance session token, never reach
#   curl's argv;
# - leave VAULT_TOKEN as it was before the hook ran, unless the job sets
#   export-token: true or maps a secret to VAULT_TOKEN;
# - print neither the token, the signed headers nor the secret values, even
#   when the caller has `set -x` on, and leave `set -x` as it found it;
# - stop the job with a clear message when a secret can't be read, or when the
#   Vault login returns no token;
# - read secret mappings from the step's variables, so a value with several
#   lines stays one value.
#
# Uses stub `docker`, `curl`, `pip3` and `python3` on PATH and dummy values; it
# never talks to Vault, AWS or Docker. Needs bash and jq.
# Run: ./tests/token_not_in_docker_argv.sh

set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT

dummy_token="dummy-token-not-a-real-secret-0123456789"
# Stands in for the signed STS headers, which carry the instance session token.
dummy_aws_headers="dummy-aws-signed-headers-not-a-real-secret-9876543210"
# The secret values the docker stub answers `vault kv get` with.
secret_values=("stub-secret-value" "stub-dash-value")
# A token the job already had before the hook ran.
caller_token="caller-token-not-a-real-secret"
failures=0

fail() {
  echo "FAIL: $*"
  failures=$((failures + 1))
}

# Stub docker: record every argument on its own line, record for each
# `docker run` whether it got the `--env VAULT_TOKEN` pair and `--rm`, and
# whether VAULT_TOKEN reached docker through the environment, and answer
# `vault kv get` with a fixed KV v2 payload, or fail as vault would when
# STUB_MODE=docker-fails.
mkdir -p "${work}/bin" "${work}/aws-bin"
cat > "${work}/bin/docker" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$@" >> "${STUB_ARGV_LOG}"
if [ "${1:-}" = "run" ]; then
  # Only docker's own options count, so scan up to the `--` before the image
  # and require that `--` to be there.
  pair="pair-missing"
  rm="rm-missing"
  saw_pair=""
  saw_rm=""
  prev=""
  for arg in "$@"; do
    if [ "${arg}" = "--" ]; then
      [ -n "${saw_pair}" ] && pair="pair-ok"
      [ -n "${saw_rm}" ] && rm="rm-ok"
      break
    fi
    if [ "${prev}" = "--env" ] && [ "${arg}" = "VAULT_TOKEN" ]; then
      saw_pair="yes"
    fi
    if [ "${arg}" = "--rm" ]; then
      saw_rm="yes"
    fi
    prev="${arg}"
  done
  echo "${pair}" >> "${STUB_RUN_LOG}"
  echo "${rm}" >> "${STUB_RUN_LOG}"
  if [ "${VAULT_TOKEN:-}" = "${EXPECTED_TOKEN}" ]; then
    echo "env-token-present" >> "${STUB_RUN_LOG}"
  else
    echo "env-token-missing" >> "${STUB_RUN_LOG}"
  fi
  if [ "${STUB_MODE:-}" = "docker-fails" ]; then
    echo "Error reading secret/test: permission denied" >&2
    exit 2
  fi
  echo '{"data":{"data":{"foo":"stub-secret-value","with-dash":"stub-dash-value"}}}'
fi
exit 0
STUB

# Stubs for the AWS auth path (only on PATH for that case): pip3 does nothing,
# the request signer returns the dummy headers, and curl records whether the
# login body came on stdin with those headers in it, then answers with the
# dummy token, as Vault would, or with no token when STUB_MODE=no-token.
cat > "${work}/aws-bin/pip3" <<'STUB'
#!/usr/bin/env bash
exit 0
STUB
cat > "${work}/aws-bin/python3" <<'STUB'
#!/usr/bin/env bash
printf '{"iam_request_url":"dXJs","iam_request_body":"Ym9keQ==","iam_request_headers":"%s"}\n' "${EXPECTED_AWS_HEADERS}"
STUB
cat > "${work}/aws-bin/curl" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$@" >> "${STUB_ARGV_LOG}"
stdin="stdin-missing"
prev=""
for arg in "$@"; do
  if [ "${prev}" = "--data-binary" ] && [ "${arg}" = "@-" ]; then
    body="$(cat)"
    if [ "$(jq -r .iam_request_headers <<< "${body}")" = "${EXPECTED_AWS_HEADERS}" ]; then
      stdin="stdin-ok"
    fi
  fi
  prev="${arg}"
done
echo "${stdin}" >> "${STUB_CURL_LOG}"
if [ "${STUB_MODE:-}" = "no-token" ]; then
  echo '{"auth":null}'
  exit 0
fi
printf '{"auth":{"client_token":"%s"}}\n' "${EXPECTED_TOKEN}"
STUB
chmod +x "${work}/bin/docker" "${work}/aws-bin/pip3" "${work}/aws-bin/python3" "${work}/aws-bin/curl"

run_hook() {
  # Runs the environment hook in a subshell, the way the agent sources it, and
  # prints the secrets it exported and whether `set -x` was on afterwards. With
  # trace=xtrace the hook runs under `set -x`; its trace goes to hook.log with
  # the rest of its output. stub_mode makes a stub fail (see the stubs above).
  local token_source="$1"
  local trace="$2"
  local stub_mode="${3:-}"
  (
    # Start from a clean slate, in case the test runs inside a job that already
    # uses this plugin.
    for var in "${!BUILDKITE_PLUGIN_VAULT_SECRETS_@}"; do
      unset "${var}"
    done
    export PATH="${work}/bin:${PATH}"
    export STUB_ARGV_LOG="${work}/argv.log"
    export STUB_RUN_LOG="${work}/run.log"
    export STUB_CURL_LOG="${work}/curl.log"
    export STUB_MODE="${stub_mode}"
    export EXPECTED_TOKEN="${dummy_token}"
    export EXPECTED_AWS_HEADERS="${dummy_aws_headers}"
    export BUILDKITE_JOB_ID="test-job"
    export VAULT_ADDR="http://vault.invalid:8200"
    export BUILDKITE_PLUGIN_VAULT_SECRETS_ENV_MY_SECRET="secret/test/foo"
    export BUILDKITE_PLUGIN_VAULT_SECRETS_ENV_MY_DASH_SECRET="secret/test/with-dash"
    unset VAULT_TOKEN
    case "${token_source}" in
      plugin-option) export BUILDKITE_PLUGIN_VAULT_SECRETS_TOKEN="${dummy_token}" ;;
      environment) export VAULT_TOKEN="${dummy_token}" ;;
      environment-and-option)
        export VAULT_TOKEN="${caller_token}"
        export BUILDKITE_PLUGIN_VAULT_SECRETS_TOKEN="${dummy_token}"
        ;;
      aws-auth) export PATH="${work}/aws-bin:${PATH}" ;;
      aws-auth-export-*)
        export PATH="${work}/aws-bin:${PATH}"
        export BUILDKITE_PLUGIN_VAULT_SECRETS_EXPORT_TOKEN="${token_source#aws-auth-export-}"
        ;;
      mapped)
        export BUILDKITE_PLUGIN_VAULT_SECRETS_TOKEN="${dummy_token}"
        export BUILDKITE_PLUGIN_VAULT_SECRETS_ENV_VAULT_TOKEN="secret/test/foo"
        ;;
    esac
    flags_after=""
    {
      if [ "${trace}" = "xtrace" ]; then
        set -x
      fi
      # shellcheck disable=SC1091
      . "${repo_root}/hooks/environment"
      flags_after="$-"
      set +x
    } > "${work}/hook.log" 2>&1
    echo "MY_SECRET=${MY_SECRET:-}"
    echo "MY_DASH_SECRET=${MY_DASH_SECRET:-}"
    if [ -z "${VAULT_TOKEN+x}" ]; then
      echo "VAULT_TOKEN_AFTER=unset"
    elif [[ "$(declare -p VAULT_TOKEN)" == "declare -x "* ]]; then
      echo "VAULT_TOKEN_AFTER=exported:${VAULT_TOKEN}"
    else
      echo "VAULT_TOKEN_AFTER=unexported"
    fi
    for var in "${!_vault_secrets@}"; do
      echo "LEFTOVER=${var}"
    done
    case "${flags_after}" in
      *x*) echo "XTRACE_AFTER=on" ;;
      *) echo "XTRACE_AFTER=off" ;;
    esac
  )
}

reset_logs() {
  : > "${work}/argv.log"
  : > "${work}/run.log"
  : > "${work}/curl.log"
  : > "${work}/hook.log"
}

check_no_leaks() {
  local label="$1" value_name value
  for value_name in dummy_token dummy_aws_headers; do
    value="${!value_name}"
    if grep -qF -- "${value}" "${work}/argv.log"; then
      fail "[${label}] ${value_name} appears in a command's argv"
    fi
    if grep -qF -- "${value}" "${work}/hook.log"; then
      fail "[${label}] ${value_name} appears in the hook's output"
    fi
  done
  for value in "${secret_values[@]}"; do
    if grep -qF -- "${value}" "${work}/hook.log"; then
      fail "[${label}] the secret value '${value}' appears in the hook's output"
    fi
  done
}

for token_source in plugin-option environment environment-and-option aws-auth aws-auth-export-true aws-auth-export-false; do
  for trace in plain xtrace; do
    label="${token_source}, ${trace}"
    reset_logs
    failures_before="${failures}"
    # Not inside `if`: bash ignores `set -e` in a condition, even after the hook
    # turns it on, so a failing command in the hook would go unnoticed.
    set +e
    out="$(run_hook "${token_source}" "${trace}")"
    hook_status=$?
    set -e
    if [ "${hook_status}" -ne 0 ]; then
      fail "[${label}] the environment hook exited non-zero; last lines of its output:"
      tail -n 5 "${work}/hook.log"
      continue
    fi

    check_no_leaks "${label}"
    # Two secrets, so two `docker run` calls, each needing all three records.
    if [ "$(grep -cx "pair-ok" "${work}/run.log")" -ne 2 ] || grep -qx "pair-missing" "${work}/run.log"; then
      fail "[${label}] not every docker run got a bare '--env VAULT_TOKEN'"
    fi
    if [ "$(grep -cx "rm-ok" "${work}/run.log")" -ne 2 ] || grep -qx "rm-missing" "${work}/run.log"; then
      fail "[${label}] not every docker run got '--rm'"
    fi
    if [ "$(grep -cx "env-token-present" "${work}/run.log")" -ne 2 ] || grep -qx "env-token-missing" "${work}/run.log"; then
      fail "[${label}] not every docker run got VAULT_TOKEN from its environment"
    fi
    if [[ "${token_source}" == aws-auth* ]]; then
      if [ "$(grep -cx "stdin-ok" "${work}/curl.log")" -ne 1 ] || grep -qx "stdin-missing" "${work}/curl.log"; then
        fail "[${label}] the AWS login request did not reach curl on stdin via '--data-binary @-'"
      fi
    fi
    if ! grep -qxF "MY_SECRET=stub-secret-value" <<< "${out}"; then
      fail "[${label}] MY_SECRET was not exported with the value from Vault"
    fi
    if ! grep -qxF "MY_DASH_SECRET=stub-dash-value" <<< "${out}"; then
      fail "[${label}] MY_DASH_SECRET was not exported with the value from Vault"
    fi
    # The build command must not inherit a token the hook obtained, unless the
    # job sets export-token: true; one the job already had is left as it was.
    if [ "${token_source}" = "environment" ] || [ "${token_source}" = "aws-auth-export-true" ]; then
      expected_token_after="exported:${dummy_token}"
    elif [ "${token_source}" = "environment-and-option" ]; then
      expected_token_after="exported:${caller_token}"
    else
      expected_token_after="unset"
    fi
    if ! grep -qxF "VAULT_TOKEN_AFTER=${expected_token_after}" <<< "${out}"; then
      fail "[${label}] VAULT_TOKEN after the hook is not '${expected_token_after%%:*}' as expected"
    fi
    if grep -q "^LEFTOVER=" <<< "${out}"; then
      fail "[${label}] the hook left helper variables behind: $(grep "^LEFTOVER=" <<< "${out}" | tr '\n' ' ')"
    fi
    if [ "${trace}" = "xtrace" ]; then
      expected_xtrace="on"
    else
      expected_xtrace="off"
    fi
    if ! grep -qxF "XTRACE_AFTER=${expected_xtrace}" <<< "${out}"; then
      fail "[${label}] the hook did not leave set -x ${expected_xtrace}"
    fi
    if [ "${failures}" -eq "${failures_before}" ]; then
      echo "ok: [${label}] token, AWS login and secrets kept out of argv and output, secrets loaded"
    fi
  done
done

# A job that maps a secret to VAULT_TOKEN gets that secret, not the login token
# and not nothing.
if grep -qxF "VAULT_TOKEN_AFTER=exported:stub-secret-value" <<< "$(run_hook mapped plain)"; then
  echo "ok: [env.VAULT_TOKEN mapping] the mapped secret is kept as VAULT_TOKEN"
else
  fail "[env.VAULT_TOKEN mapping] VAULT_TOKEN after the hook is not the mapped secret"
fi

# Another variable's value with several lines stays one value: its later lines
# are not read as mappings.
label="plugin-option, value with several lines"
reset_logs
failures_before="${failures}"
set +e
out="$(NOTE=$'first line\nBUILDKITE_PLUGIN_VAULT_SECRETS_ENV_EXTRA=secret/test/foo' run_hook plugin-option plain)"
hook_status=$?
set -e
if [ "${hook_status}" -ne 0 ]; then
  fail "[${label}] the environment hook exited ${hook_status}, not 0"
fi
if ! grep -qxF "MY_SECRET=stub-secret-value" <<< "${out}" ||
  ! grep -qxF "MY_DASH_SECRET=stub-dash-value" <<< "${out}"; then
  fail "[${label}] not both mapped secrets were loaded"
fi
if [ "$(grep -cx "run" "${work}/argv.log")" -ne 2 ]; then
  fail "[${label}] the hook did not run docker exactly twice"
fi
if [ "${failures}" -eq "${failures_before}" ]; then
  echo "ok: [${label}] only the step's own mappings were read"
fi

# A secret that can't be read stops the job, naming the path.
label="plugin-option, secret read fails"
reset_logs
failures_before="${failures}"
set +e
run_hook plugin-option xtrace docker-fails > /dev/null
hook_status=$?
set -e
if [ "${hook_status}" -ne 1 ]; then
  fail "[${label}] the environment hook exited ${hook_status}, not 1"
fi
if ! grep -qF "Could not read 'secret/test' from Vault" "${work}/hook.log"; then
  fail "[${label}] the hook did not say which secret it could not read"
fi
check_no_leaks "${label}"
if [ "${failures}" -eq "${failures_before}" ]; then
  echo "ok: [${label}] the hook stopped and named the path"
fi

# A Vault login that returns no token stops the job before any secret is read.
label="aws-auth, login returns no token"
reset_logs
failures_before="${failures}"
set +e
run_hook aws-auth xtrace no-token > /dev/null
hook_status=$?
set -e
if [ "${hook_status}" -ne 1 ]; then
  fail "[${label}] the environment hook exited ${hook_status}, not 1"
fi
if ! grep -qF "Could not find 'VAULT_TOKEN' in the environment!" "${work}/hook.log"; then
  fail "[${label}] the hook did not say it has no Vault token"
fi
if [ -s "${work}/run.log" ]; then
  fail "[${label}] the hook ran docker without a Vault token"
fi
check_no_leaks "${label}"
if [ "${failures}" -eq "${failures_before}" ]; then
  echo "ok: [${label}] the hook stopped before running docker"
fi

if [ "${failures}" -ne 0 ]; then
  echo "${failures} check(s) failed"
  exit 1
fi
echo "all checks passed"
