#!/usr/bin/env bash
# shellcheck disable=SC2154 # basedir and image are set by hooks/environment, which sources this file

SIGN_REQUEST_FILE_PATH="$basedir/lib/sign-request.py"

function vault_auth_aws() {
  # parse auth data
  auth_url="${VAULT_ADDR}/v1/auth"
  if [ -n "${BUILDKITE_PLUGIN_VAULT_SECRETS_AUTH_PATH:-"aws"}" ]; then
    auth_url="${auth_url}/${BUILDKITE_PLUGIN_VAULT_SECRETS_AUTH_PATH:-"aws"}/login"
  fi
  if [ -n "${BUILDKITE_PLUGIN_VAULT_SECRETS_AUTH_HEADER:-${VAULT_ADDR}}" ]; then
    VAULT_IAM_SERVER_HEADER=$(echo "${BUILDKITE_PLUGIN_VAULT_SECRETS_AUTH_HEADER:-${VAULT_ADDR}}" | sed 's/.*:\/\///' | sed 's/:.*//' | sed 's/\/.*//')
  fi
  # Sign with the standard library and the AWS CLI's credentials. Nothing is
  # installed when that fails: this runs on shared build machines, where a pip
  # install would stay for every other repo's jobs.
  if ! signed_request=$(python3 "${SIGN_REQUEST_FILE_PATH}" "${VAULT_IAM_SERVER_HEADER}"); then
    echo "--- :skull_and_crossbones: Could not sign the Vault login with the AWS CLI's credentials (see the error above)" >&2
    exit 1
  fi
  iam_request_url=$(echo "$signed_request" | jq -r .iam_request_url)
  iam_request_body=$(echo "$signed_request" | jq -r .iam_request_body)
  iam_request_headers=$(echo "$signed_request" | jq -r .iam_request_headers)
  data=$(cat <<EOF
{
  "role":"${BUILDKITE_PLUGIN_VAULT_SECRETS_AUTH_ROLE:-"buildkite"}",
  "iam_http_request_method": "POST",
  "iam_request_url": "$iam_request_url",
  "iam_request_body": "$iam_request_body",
  "iam_request_headers": "$iam_request_headers"
}
EOF
)
  # Send the login request on stdin (`--data-binary @-`, which sends it byte for
  # byte): its signed headers carry the instance's AWS session token, and on
  # curl's command line they would show up in `ps` output for as long as the
  # login takes. printf is a shell builtin, so the request never reaches any
  # command's argv.
  response=$(printf '%s' "$data" | curl --request POST --fail-with-body --data-binary @- "$auth_url")
  # A response with no token leaves VAULT_TOKEN empty, and the hook stops there.
  VAULT_TOKEN=$(jq -r '.auth.client_token // empty' <<< "$response")
  export VAULT_TOKEN
}

function strip_quotes() {
  echo "${1}" | sed "s/^[[:blank:]]*//g;s/[[:blank:]]*$//g;s/[\"']//g"
}

function get_secret_value() {
  local secretPath="$1"
  local secretKey="$2"
  local secrets;
  echo -e "\033[31m" >&2
  # Pass VAULT_TOKEN by name only: `--env VAULT_TOKEN` with no value tells
  # docker to copy it from its own environment. The token never appears in
  # docker's argv, so it stays out of `ps` output and logs. `--rm` removes the
  # container, and the token in its config, as soon as `vault kv get` exits;
  # vault's errors still reach the job log through docker's stderr.
  export VAULT_TOKEN
  secrets=$(docker run \
      --rm \
      --cap-add IPC_LOCK \
      --env VAULT_TOKEN \
      -- \
      "${image}" \
      vault kv get \
      -address "${VAULT_ADDR}" \
      -format=json \
      "${secretPath}")
  local result=$?
  echo -e "\033[0m" >&2
  if [[ $result -ne 0 ]]; then
    echo "--- :skull_and_crossbones: Could not read '${secretPath}' from Vault (see the error above)" >&2
    exit 1
  fi
  echo "${secrets}" | jq -r .data.data."[\"${secretKey}\"]"
}

load_secret_into_env() {
  local export_name="$1"
  local secret_path="$2"
  local secret_key="$3"
  local secret_value
  echo "Reading ${secret_path}/${secret_key} from Vault into environment variable ${export_name}"
  secret_value="$(get_secret_value "${secret_path}" "${secret_key}")"
  export "${export_name}=${secret_value}"
}
