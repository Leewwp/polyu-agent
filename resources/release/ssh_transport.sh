#!/usr/bin/env bash

pin_production_host() {
    local directory=$1 entry fingerprint public_key_pattern
    [[ "$DEPLOY_HOST" =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]*$ && "$DEPLOY_USER" =~ ^[a-z_][a-z0-9_-]*$ &&
       "$DEPLOY_HOST_FINGERPRINT" =~ ^SHA256:[a-zA-Z0-9+/]{43}$ && -n "$DEPLOY_KEY" ]] || return 1
    public_key_pattern='^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(256|384|521)) [a-zA-Z0-9+/]+={0,2}$'
    while IFS= read -r entry; do
        if [[ ! "$entry" =~ $public_key_pattern ]] ||
           ! fingerprint=$(printf '%s\n' "$entry" | ssh-keygen -E sha256 -lf - 2>/dev/null | awk '{print $2}'); then
            return 1
        fi
        if [[ "$fingerprint" == "$DEPLOY_HOST_FINGERPRINT" ]]; then
            printf 'polyu-production %s\n' "$entry" > "$directory/known_hosts"
            break
        fi
    done <<<"$DEPLOY_HOST_PUBLIC_KEYS"
    [[ -s "$directory/known_hosts" ]] || return 1
    printf '%s\n' "$DEPLOY_KEY" > "$directory/identity"
    unset DEPLOY_KEY
    cat > "$directory/ssh_config" <<EOF
Host production
    HostName $DEPLOY_HOST
    User $DEPLOY_USER
    BatchMode yes
    IdentitiesOnly yes
    IdentityAgent none
    IdentityFile "$directory/identity"
    PreferredAuthentications publickey
    HostKeyAlias polyu-production
    UserKnownHostsFile "$directory/known_hosts"
    GlobalKnownHostsFile /dev/null
    StrictHostKeyChecking yes
    UpdateHostKeys no
    ConnectTimeout 15
    ServerAliveInterval 10
    ServerAliveCountMax 2
    RequestTTY no
    ClearAllForwardings yes
EOF
}
