{ inputs, ... }:
{
  # The interactive home of the dev box: the pi agent from the dotfiles flake
  # and the model gateway it answers from. nix-config's own shell and neovim
  # modules reach this user through tier-server's sharedModules already.
  flake.modules.nixos.devbox-home =
    { config, lib, ... }:
    let
      cfg = config.struble.devbox;
      user = "mestruble";
      litellmKey = "users/${user}/litellm-key";
    in
    {
      config = lib.mkIf cfg.humanSetup.enable {
        # pi reads the key as the account the login server starts sessions as.
        sops.secrets.${litellmKey} = {
          owner = user;
        };
        sops.secrets."users/${user}/github-token" = {
          owner = user;
        };

        home-manager.users.${user} =
          { config, osConfig, pkgs, lib, ... }:
          {
            imports = [ inputs.dotfiles.homeModules.pi ];

            # mjolnir/qwen4-35b-512k as the startup model on every devbox,
            # mirroring the MacStruble host (owner call 2026-12-12): without a
            # saved default, pi's startup resolution takes the first
            # enabledModels entry, which on the devboxes is Qwen3.6-35B-A3B.
            # defaultModel is the bare id: pi matches it against model.id
            # under defaultProvider, and a provider-qualified value never
            # matches, falling back to the first enabled model. The saved
            # default only wins while it is in scope, so enabledModels is
            # pinned here too: pi's own additions to it survive until the
            # next switch, which restores this list.
            programs.ai-agents.pi.config = {
              defaultProvider = "mjolnir";
              defaultModel = "qwen4-35b-512k";
              enabledModels = [
                "mjolnir/swift-qwen3.8-27b"
                "mjolnir/qwen3.8-flash-next"
                "mjolnir/Qwen3.6-35B-A3B"
                "mjolnir/qwen4-35b"
                "mjolnir/qwen4-35b-512k"
                "mjolnir/qwen4-35b-1m"
                "mjolnir/gemma-4-26b-a4b"
                "mjolnir/gemma-4-26b-a4b-think"
              ];
            };

            # Only the Macs' Homebrew provides these otherwise.
            programs.pi-extensions.runtimeTools.enable = true;

            # The verifier (kev-server) needs MLX; off, skill-router falls
            # back to its rules.
            programs.pi-extensions.decider.enable = false;

            programs.pi-extensions.memory.enable = false;

            # The credential helper below is the push credential.
            programs.pi-extensions.knowledge-base.autoPush = true;

            # The helper answers github.com's prompt from the sops-rendered
            # token, so nothing is stored outside sops.
            programs.git = {
              enable = true;
              settings = {
                user = {
                  name = "Matt Struble";
                  email = "4325029+mattstruble@users.noreply.github.com";
                };
                credential."https://github.com".helper =
                  toString (pkgs.writeShellScript "github-credential-helper" ''
                    if [ "$1" = get ]; then
                      printf 'username=mattstruble\n'
                      printf 'password=%s\n' "$(cat ${osConfig.sops.secrets."users/${user}/github-token".path})"
                    fi
                  '');
                # PATs only authenticate HTTPS; an ssh:// remote bypasses the
                # helper above and uses the box's own SSH key. Rewriting to
                # HTTPS makes every clone push through the helper.
                url."https://github.com/".insteadOf = "git@github.com:";
              };
            };

            home.activation.ghAuth = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
              if [ -s "${osConfig.sops.secrets."users/${user}/github-token".path}" ]; then
                ${lib.getExe pkgs.gh} auth login --with-token \
                  < ${osConfig.sops.secrets."users/${user}/github-token".path} || true
              fi
            '';
            home.packages = [ pkgs.gh ];

            # The server is added by dotfiles' modules/rex.nix, which
            # homeModules.pi does not import — alone, this registers nothing.
            programs.pi-extensions.mcp.rexCommunity.enable = true;

            home.file.".pi/agent/models.json".text = builtins.toJSON {
              providers.mjolnir = {
                baseUrl = "http://10.0.0.4:8000/v1";
                api = "openai-completions";
                # pi resolves a leading `!command` per request; the sops file only
                # exists post-activation, so builtins.readFile cannot inline it.
                apiKey = "!cat ${osConfig.sops.secrets.${litellmKey}.path}";
                compat = {
                  supportsDeveloperRole = false;
                  supportsReasoningEffort = false;
                  sendSessionAffinityHeaders = true;
                };
                # The ids are the gateway's routes, not the deployment names, and
                # every model is on-demand: the first request pays the wake.
                models = [
                  {
                    id = "swift-qwen3.8-27b";
                    reasoning = true;
                    contextWindow = 131072;
                  }
                  {
                    id = "qwen3.8-flash-next";
                    reasoning = true;
                    contextWindow = 262144;
                    # Strata reads reasoning_effort per request; llama.cpp fixes it
                    # per deployment.
                    compat.supportsReasoningEffort = true;
                  }
                  {
                    id = "Qwen3.6-35B-A3B";
                    reasoning = true;
                    contextWindow = 262144;
                  }
                  # The qwen4 fleet (see nix/hosts/mjolnir + the qwen4-fleet-deployment
                  # plan): contextWindow tracks each endpoint's ceiling.
                  {
                    id = "qwen4-35b";
                    reasoning = true;
                    contextWindow = 262144;
                  }
                  {
                    id = "qwen4-35b-512k";
                    reasoning = true;
                    contextWindow = 524288;
                    compat.supportsReasoningEffort = true;
                  }
                  {
                    id = "qwen4-35b-1m";
                    reasoning = true;
                    contextWindow = 1048576;
                    compat.supportsReasoningEffort = true;
                  }
                  {
                    id = "qwen4-35b";
                    reasoning = true;
                    contextWindow = 262144;
                    compat.supportsReasoningEffort = true;
                    # The reviewer tier's server config carries a vision
                    # section (the strata-vision reader, PR #325); without
                    # this, pi replaces every image with a text placeholder
                    # before it reaches the gateway.
                    input = [ "text" "image" ];
                  }
                  {
                    id = "qwen4-35b-512k";
                    reasoning = true;
                    contextWindow = 524288;
                    compat.supportsReasoningEffort = true;
                    input = [ "text" "image" ];
                  }
                  {
                    id = "qwen4-35b-1m";
                    reasoning = true;
                    contextWindow = 1048576;
                    compat.supportsReasoningEffort = true;
                    input = [ "text" "image" ];
                  }
                  {
                    id = "gemma-4-26b-a4b";
                    reasoning = false;
                    contextWindow = 131072;
                  }
                  {
                    id = "gemma-4-26b-a4b-think";
                    reasoning = true;
                    contextWindow = 131072;
                  }
                ];
              };
            };

            # Rex writes its own files into ~/.config/rex, so the link names only
            # init.lua, and the clone — not the store — holds it.
            xdg.configFile."rex/init.lua".source = config.lib.file.mkOutOfStoreSymlink "${config.programs.dotfiles.path}/rex/.config/rex/init.lua";
          };
      };
    };
}
