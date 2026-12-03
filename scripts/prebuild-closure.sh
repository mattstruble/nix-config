#!/usr/bin/env bash
# Realise a node's deploy closure on the host nix/tools/deploy.nix names for it
# and push it to the node, before deploy-rs runs. A node with no named builder
# realises its own closure and this script is a no-op.
#
# deploy-rs still runs afterwards and still builds remotely: the path it asks
# the node to realise is the one pushed here, already valid, so its build step
# returns without compiling and activation, magicRollback and the confirm
# timeout are exactly what they were.
set -euo pipefail

if [ $# -lt 1 ]; then
  echo "usage: $0 <host>" >&2
  exit 2
fi

host=$1

builder=$(nix eval --raw ".#deployBuilders.${host}")
if [ -z "$builder" ]; then
  echo "$host realises its own closure; nothing to pre-build"
  exit 0
fi

# deploy-rs, under this repo's remoteBuild = true, imports the profile's .drv
# with `nix copy --derivation --to ssh-ng://<sshUser>@<node>` and realises it
# with `nix build --store ssh-ng://<sshUser>@<node>`; the ssh:// scheme belongs
# to the copy step that mode skips. This script makes the same two kinds of call
# over the same ssh-ng addresses — a build, on the builder instead of the node,
# and a push from builder to node. The build is the one extra trust it needs: a
# daemon builds only for a user it lists in nix.settings.trusted-users, which is
# why the builder host lists this ssh user (nix/hosts/roque/default.nix).
user=$(nix eval --raw ".#deploy.nodes.${host}.profiles.system.sshUser")
if [ -z "$user" ]; then
  echo "$host's deploy profile has no sshUser" >&2
  exit 1
fi
builder_store="ssh-ng://${user}@${builder}"
node_store="ssh-ng://${user}@${host}"

# The profile path, not config.system.build.toplevel: the profile path is what
# deploy-rs realises on the node, and a pushed closure only spares that build
# when it is the same path.
closure=$(nix build -L --no-link --print-out-paths \
  --store "$builder_store" \
  ".#deploy.nodes.${host}.profiles.system.path" | tail -n1)

nix copy --from "$builder_store" --to "$node_store" "$closure"
echo "pushed $host's closure from $builder ($closure)"
