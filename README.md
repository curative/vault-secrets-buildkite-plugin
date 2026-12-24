# Vault Secrets Buildkite Plugin

Provides Secrets stored in Vault as environment variables in buildkite pipeline

Only support KVV2 vault secrets backend.

## Example

Add the following to your `pipeline.yml`:

### Example with Vault Token
```yml
steps:
  - command: ls
    plugins:
      - curative/vault-secrets#v0.3.6:
          image: 'vault' # optional. Defaults to https://hub.docker.com/_/vault
          tag: "1.10.2" # optional. Defaults to 1.10.2
          address: "http://vault-server:8200" # optional. plugin will error when VAULT_ADDR is also not in env.
          token: "123ASda" # optional. plugin will error when VAULT_TOKEN is also not in env. 
          env:
            MY_SECRET: secret/foo # where foo is the secret key
            MY_OTHER_SECRET: secret/path/foo # Where secret/path is the vault path to the secret and foo is the secret key
```

### Example with Auth Metadata
```yml
steps:
  - command: ls
    plugins:
      - curative/vault-secrets#v0.3.6:
          image: 'vault' # optional. Defaults to https://hub.docker.com/_/vault
          tag: "1.10.2" # optional. Defaults to 1.10.2
          address: "http://vault-server:8200" # optional. plugin will error when VAULT_ADDR is also not in env.
          auth:
            method: aws # optional. defaults to vault login method `aws`
            role: example-role # optional. defaults to vault aws auth role `buildkite`
            path: aws/custom/path # optional. Vault Auth backend path. defaults to `aws`
            header: vault.service.consul # optional. Defaults to vault_addr server name
          env:
            MY_SECRET: secret/foo # where foo is the secret key
            MY_OTHER_SECRET: secret/path/foo # Where secret/path is the vault path to the secret and foo is the secret key
```

The build command does not receive the Vault token the plugin used: after loading the secrets, `VAULT_TOKEN` goes back to what it was before the plugin ran, or is removed. Two things keep it: `export-token: true`, or a secret mapped to `VAULT_TOKEN` in `env`.

With `auth`, the plugin signs the Vault login with the credentials of the AWS CLI on the agent, which must be v2.9 or later. It installs nothing. If the CLI gives no credentials after three tries, or is missing or too old, the job stops with a message that says which.

## Developing

### Test
```shell
vault kv put secrets/buildkite/test foo1=bar foo=bar
BUILDKITE_PLUGIN_VAULT_ENV_SECRETS_ENV_FOO1=secrets/buildkite/test/foo1 BUILDKITE_PLUGIN_VAULT_ENV_SECRETS_ENV_FOO=secrets/buildkite/test/foo  BUILDKITE_JOB_ID=123 VAULT_TOKEN=$(cat ~/.vault-token) ./hooks/environment
```

### Token handling check
`tests/token_not_in_docker_argv.sh` runs the environment hook against stub `docker` and `curl` commands with dummy values, for the `token` option, an inherited `VAULT_TOKEN` and the AWS auth path, each with and without `set -x`. It checks that the token is passed to `docker run` as a bare `--env VAULT_TOKEN` (copied from docker's environment), that every `docker run` uses `--rm` so no stopped container keeps the token in its config, and that the signed AWS login request reaches `curl` on stdin (`--data-binary @-`). Neither the token nor the signed headers may appear in any command's argv, where they would show up in `ps` output and logs, and neither they nor the secret values may appear in the hook's output, even under `set -x`; the hook must leave `set -x` as it found it. It also checks that `VAULT_TOKEN` is back to what it was before the hook ran, unless `export-token: true` is set or a secret is mapped to `VAULT_TOKEN`. Two more cases check that a failed secret read and a Vault login with no token each stop the job with a clear message. It needs only bash and jq, and runs in GitHub Actions on every pull request. `python3 -m unittest discover -s tests` covers the AWS login signing, and `shellcheck hooks/environment lib/shared.sh tests/*.sh` should exit 0.

```shell
./tests/token_not_in_docker_argv.sh
python3 -m unittest discover -s tests
```

## TODO
1. Add vault auth support

## Contributing

1. Fork the repo
2. Make the changes
3. Run the tests
4. Commit and push your changes
5. Send a pull request