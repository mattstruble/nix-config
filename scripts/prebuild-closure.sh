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

# deploy-rs uses one ssh-ng address for both the copy and the realise; the
# legacy ssh:// scheme drives nix-store --serve on the target as an untrusted
# user, which refuses imports. Same URL here, so no trust relationship beyond
# the deploy's own is needed.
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
