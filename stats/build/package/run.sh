#!/bin/sh

ssh_copy_keys() {
    rm -f /root/.ssh/id_rsa
    rm -f /root/.ssh/known_hosts
    ssh-keygen -q -t rsa -N '' -f /root/.ssh/id_rsa
    publish_key

    ssh-keyscan -p 2022 -t rsa -T 3 isard-hypervisor > /root/.ssh/known_hosts
}

publish_key() {
    _keys_dir=${HYPERVISOR_AUTHORIZED_KEYS_DIR:-/hypervisor-authorized-keys}
    _pub=${STATS_SSH_PUBLIC_KEY:-/root/.ssh/id_rsa.pub}
    if [ -d "$_keys_dir" ] && [ -f "$_pub" ]; then
        cp "$_pub" "$_keys_dir/.authorized_keys.tmp" &&
            chmod 644 "$_keys_dir/.authorized_keys.tmp" &&
            mv "$_keys_dir/.authorized_keys.tmp" "$_keys_dir/authorized_keys"
    fi
}

[ "${STATS_RUN_SH_LIB:-}" = 1 ] && return 0

if [ "$FLAVOUR" = "all-in-one" ] || [ "$FLAVOUR" = "hypervisor" ] || [ "$FLAVOUR" = "hypervisor-standalone" ] || [ "$FLAVOUR" = "" ]; then
    while [ -z "$( socat -T2 stdout tcp:isard-hypervisor:2022,connect-timeout=2,readbytes=1 2>/dev/null )" ]; do
        echo "Waiting for hypervisor sshd service to be up..."
        sleep 2
    done
    sleep 2

    if [ ! -f /root/.ssh/id_rsa ]; then
        ssh_copy_keys
    fi
    publish_key

    until ssh -p 2022 root@isard-hypervisor "test -e /var/run/libvirt/libvirt-sock-ro" > /tmp/libvirt.log 2>&1; do
        # Copy keys if they are missing
        if grep -q "Permission denied" /tmp/libvirt.log; then
            ssh_copy_keys

        # Copy keys if the hypervisor has changed keys
        elif grep -q "WARNING" /tmp/libvirt.log; then
            ssh_copy_keys

        else
            echo "Waiting for libvirt service to be started"
            sleep 2
        fi
    done
fi

if [ -n "$TF_VAR_private_key" ]; then
    export TF_VAR_private_key_path=/oci-private.key
    echo "$TF_VAR_private_key" > $TF_VAR_private_key_path
fi

/stats
