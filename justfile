# vim: set ft=make :
# https://github.com/notthebee/nix-config/blob/main/justfile
set quiet

lint:
  pre-commit install
  pre-commit run --all-files

update:
  nix flake update

deploy $host:
	nix run .#deploy-rs -- .#{{host}}

check-clean:
	if [ -n "$(git status --porcelain)" ]; then echo -e "\e[31merror\e[0m: git tree is dirty. Refusing to copy configuration." >&2; exit 1; fi

copy $host: check-clean
	rsync -ax --delete --rsync-path="sudo rsync" ./ {{host}}:/etc/nixos/

build-rpi $host:
	./scripts/build-rpi-image.sh {{host}}

build-rpi-images:
	just build-rpi clown
	just build-rpi pebble
	just build-rpi thistle
	just build-rpi sevro

build: build-rpi-images

# Render every app chart under k8s/apps/ — the directories carrying a Chart.yaml,
# which is the same rule nix/services/k3s.nix applies, so an app cannot render
# here and be missing from the deploy, or the other way round. The values a build
# supplies are eval'd from nix, so the preview applies what production applies.
#
# One chart's render failure must neither stop the others nor hide: the loop keeps
# going and the recipe still exits non-zero, because a preview that shows the
# healthy charts and says nothing about the broken one reads as "nothing changed".
#
# The per-chart helm arguments accumulate in the positional parameters (`set --`),
# not in a bash array: just runs this under the default `sh -cu`, and where
# /bin/sh is a true POSIX shell (dash) `F=(...)` is a syntax error that kills the
# recipe before the first chart renders.
[doc("Render every app chart under k8s/apps/")]
k8s-render:
	rc=0; V=$(mktemp -d); \
	for c in k8s/apps/*/; do \
	[ -f "$c/Chart.yaml" ] || continue; \
	name=$(basename "$c"); \
	set -- -f "$c/values.yaml"; \
	for f in "$c"values/*.yaml; do if [ -f "$f" ]; then set -- "$@" -f "$f"; fi; done; \
	if nix eval --raw ".#nixosConfigurations.mjolnir.config.services.k3s.appChartValues.$name" > "$V/$name.yaml" 2>/dev/null; then \
	set -- "$@" -f "$V/$name.yaml"; \
	else rm -f "$V/$name.yaml"; fi; \
	helm template "$name" "$c" "$@" || { echo "error: the $name chart failed to render" >&2; rc=1; }; \
	done; \
	rm -rf "$V"; exit $rc

# Mint a named LiteLLM key (alias=<name> -> per-source prometheus label), store
# it in sops, print it. Requires the gateway deployed (just deploy mjolnir).
mint-key name:
	@bash scripts/mint-litellm-key.sh "{{name}}"

# The e-ink frame's firmware credentials. Edit through sops, then write the
# plaintext working copy ESPHome reads (eink/secrets.yaml, gitignored). The
# decrypt line redirects into that file, so no secret value ever appears in
# this recipe's printed output.
eink-secrets-edit:
	sops eink/secrets.sops.yaml

eink-secrets:
	# umask 077: the file holds the WiFi passphrase and the api key in
	# cleartext, and it is the one plaintext copy on any disk. The temp file
	# lives inside eink/ so the final move is always a same-filesystem rename
	# (an interrupted cross-device copy is the original truncation hazard back
	# again), and the trap removes it on failure — a failed decrypt must
	# leave neither a zero-byte secrets file nor a partial one lying around.
	tmp=$(mktemp eink/.secrets.XXXXXX) && trap 'rm -f "$tmp"' EXIT && umask 077 && sops -d eink/secrets.sops.yaml > "$tmp" && mv "$tmp" eink/secrets.yaml
	@echo "wrote eink/secrets.yaml (0600)"
