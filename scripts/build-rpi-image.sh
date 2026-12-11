#!/usr/bin/env bash
# Build one rpi host's SD image on the emulation build host and copy it back.
#
# The aarch64 sdImage derivation cannot execute on the Mac (Linux build
# jobs); the build host emulates aarch64 via binfmt. The image needs the
# cluster bootstrap age identity decrypted outside the nix sandbox — without
# it a burned card cannot decrypt its own user passwords on first boot and no
# ssh user is ever created. The decrypted key and the synced tree live under
# /tmp on the build host; the key is removed when the script exits, the
# synced tree is left for the next invocation.
set -euo pipefail

if [ $# -lt 1 ]; then
  echo "usage: $0 <host> [build-host]" >&2
  exit 2
fi

host=$1
build_host=${2:-roque}

repo=/var/tmp/nix-config-rpi-build

# --no-perms: the tree holds symlinks (e.g. .envrc) and the macOS rsync
# lchmod on them exits 23 against the Linux target, killing the build under
# set -e; nothing in the synced tree needs preserved modes.
rsync -a --no-perms --delete --exclude .git --exclude 'result*' ./ "$build_host:$repo/"

# The dev-box home out-of-store-links into ~/dotfiles and reads ~/llm-wiki;
# a card without them fails its first home-manager activation. Sync the clones
# to the build host so the image bakes them into /home/mestruble.
ssh "$build_host" "mkdir -p /var/tmp/nix-config-rpi-clones/dotfiles /var/tmp/nix-config-rpi-clones/llm-wiki"
rsync -a --no-perms --delete "$HOME/dotfiles/" "$build_host:/var/tmp/nix-config-rpi-clones/dotfiles/"
rsync -a --no-perms --delete "$HOME/llm-wiki/" "$build_host:/var/tmp/nix-config-rpi-clones/llm-wiki/"

# The age key decrypts LOCALLY (this Mac is a recipient of
# rpi-cluster-secrets.yaml) and stages on the build host. The old path
# root-decrypted remotely via roque's host key, which needed passwordless
# sudo roque no longer grants.
key_stage=/var/tmp/rpi-cluster-age-key
rm -f "$key_stage"
SOPS_AGE_KEY=$(nix shell nixpkgs#ssh-to-age -c ssh-to-age -private-key < /etc/ssh/ssh_host_ed25519_key) \
  nix shell nixpkgs#sops -c sops -d --extract '["rpi-cluster/age-key"]' nix/hosts/rpi-cluster-secrets.yaml > "$key_stage"
rsync -a --no-perms "$key_stage" "$build_host:/var/tmp/rpi-cluster-age-key"
rm -f "$key_stage"

# $key/$repo/$host are expanded client-side on purpose
# shellcheck disable=SC2029
out=$(ssh "$build_host" "RPI_CLUSTER_AGE_KEY_FILE=/var/tmp/rpi-cluster-age-key RPI_DOTFILES_SRC=/var/tmp/nix-config-rpi-clones/dotfiles RPI_LLM_WIKI_SRC=/var/tmp/nix-config-rpi-clones/llm-wiki nix build --impure -L --no-link --print-out-paths $repo#nixosConfigurations.$host.config.system.build.sdImage" | tail -n1)
echo "built $out"

# --partial --inplace: a several-GB image takes longer than one sitting, and
# without this every interrupted pull restarts from zero.
rsync -a --partial --inplace "$build_host:$out/sd-image/$host.img" "result-$host.img"
echo "wrote result-$host.img"

# shellcheck disable=SC2029
ssh "$build_host" "rm -f /var/tmp/rpi-cluster-age-key"
