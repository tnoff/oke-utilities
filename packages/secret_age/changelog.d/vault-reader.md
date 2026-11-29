Added a Vault reader that reports the age of the runtime secrets in OCI Vault (tnoff/terraform#341), from the time the current version of each secret was created. Metadata only: it lists secrets tagged Purpose=runtime-secrets and their versions and never fetches a value. Off unless ENABLE_VAULT_READER=true.

OCI authentication, date handling and grading moved into a shared module used by both the IAM and Vault readers.
