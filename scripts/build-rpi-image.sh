#!/usr/bin/env bash
# Build one rpi host's SD image on the build host (binfmt) and copy it back.
#
# The image needs the cluster bootstrap age identity decrypted outside the
# nix sandbox — without it a burned card cannot decrypt its own user
# passwords on first boot and no ssh user is ever created. I decrypt it here
# (this Mac is a recipient of the sops file), stage it on the build host
# readable only by root, and remove both copies when the script exits; the
# synced tree and clones stay under /var/tmp for the next invocation.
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

# The dev-box home links into ~/dotfiles and reads ~/llm-wiki; every pi is
# a devbox now, so every build stages the clones. The staging dir is 0700:
# the clones carry .git history that the build host's other users must not
# reach.
ssh "$build_host" "mkdir -p -m 700 /var/tmp/nix-config-rpi-clones/dotfiles /var/tmp/nix-config-rpi-clones/llm-wiki"
rsync -a --no-perms --delete "$HOME/dotfiles/" "$build_host:/var/tmp/nix-config-rpi-clones/dotfiles/"
rsync -a --no-perms --delete "$HOME/llm-wiki/" "$build_host:/var/tmp/nix-config-rpi-clones/llm-wiki/"

key_remote=/var/tmp/rpi-cluster-age-key
key_stage=/var/tmp/rpi-cluster-age-key

# The age key decrypts locally and stages on the build host readable only by
# root (umask 077 on the remote write); the whole flow cleans up on any exit.
trap 'rm -f "$key_stage"; ssh "$build_host" "rm -f $key_remote" >/dev/null 2>&1 || true' EXIT
rm -f "$key_stage"
[ -r /etc/ssh/ssh_host_ed25519_key ] || { echo "Mac ssh host key is not readable unprivileged; cannot derive the sops key" >&2; exit 1; }
SOPS_AGE_KEY=$(nix shell nixpkgs#ssh-to-age -c ssh-to-age -private-key < /etc/ssh/ssh_host_ed25519_key) \
  nix shell nixpkgs#sops -c sops -d --extract '["rpi-cluster/age-key"]' nix/hosts/rpi-cluster-secrets.yaml | ssh "$build_host" 'umask 077; rm -f /var/tmp/rpi-cluster-age-key; cat > /var/tmp/rpi-cluster-age-key'

# $repo and the clone dirs are expanded client-side on purpose
# shellcheck disable=SC2029
out=$(ssh "$build_host" "RPI_CLUSTER_AGE_KEY_FILE=$key_remote RPI_DOTFILES_SRC=/var/tmp/nix-config-rpi-clones/dotfiles RPI_LLM_WIKI_SRC=/var/tmp/nix-config-rpi-clones/llm-wiki nix build --impure -L --no-link --print-out-paths $repo#nixosConfigurations.$host.config.system.build.sdImage" | tail -n1)
echo "built $out"

# --partial --inplace: a several-GB image takes longer than one sitting, and
# without this every interrupted pull restarts from zero.
rsync -a --partial --inplace "$build_host:$out/sd-image/$host.img" "result-$host.img"
echo "wrote result-$host.img"

ssh "$build_host" "rm -f /var/tmp/rpi-cluster-age-key"
