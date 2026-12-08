#!/bin/sh
# Swaps the device certificate for temporary AWS credentials, repeatedly.
umask 077
while true; do
  if resp=$(curl -sS --fail --max-time 30 \
        --cert /certs/certificate.pem.crt \
        --key /certs/private.pem.key \
        --cacert /certs/AmazonRootCA1.pem \
        "https://${CRED_ENDPOINT}/role-aliases/GSRoleAlias/credentials") &&
     printf '%s' "$resp" | jq -er '.credentials |
       "[AmazonCloudWatchAgent]\naws_access_key_id=\(.accessKeyId)\naws_secret_access_key=\(.secretAccessKey)\naws_session_token=\(.sessionToken)"' \
       > /creds/credentials.tmp
  then
    mv /creds/credentials.tmp /creds/credentials
    sleep 600
  else
    echo "credential refresh failed, retrying" >&2
    sleep 30
  fi
done
 
