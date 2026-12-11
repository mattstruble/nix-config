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
        # dotfiles/docs/home-modules.md lists allowUnfree on the package set
        # home-manager receives as a consumer requirement, and
        # home-manager.useGlobalPkgs makes that set the system's.
        nixpkgs.config.allowUnfree = true;

        sops.secrets.${litellmKey} = {
          # sops-nix renders 0400 root:root; pi reads the key as the account the
          # Rex login server starts sessions as.
          owner = user;
        };
        sops.secrets."users/${user}/github-token" = {
          owner = user;
        };

        home-manager.users.${user} =
          { config, osConfig, pkgs, lib, ... }:
          {
            imports = [ inputs.dotfiles.homeModules.pi ];

            # Nothing else on a Pi provides pi's runtime tools; the Macs get them
            # from Homebrew.
            programs.pi-extensions.runtimeTools.enable = true;

            # The skill-router verifier is kev-server, which needs MLX on Apple
            # silicon. Off, skill-router uses its rule fallback with no per-turn
            # timeout.
            programs.pi-extensions.decider.enable = false;

            # The memory gateway is a later slice of the sandbox plan.
            programs.pi-extensions.memory.enable = false;

            # The wiki clone has a push credential once the github-token lands
            # (the credential helper below); autoPush only writes the note and
            # runs the push git already knows how to do.
            programs.pi-extensions.knowledge-base.autoPush = true;

            # Git identity for the branches and PRs agents open from here.
            # This HM removed programs.git.{userName,userEmail,config} in favor
            # of settings (the INI render); the credential helper answers
            # github.com's prompt from the sops-rendered token — nothing stored
            # outside sops. Fine-grained PATs are the password half, username
            # is informational.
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
              };
            };

            # PR creation goes through the gh API; the stored token authenticates
            # it at activation and every non-expired session after.
            home.activation.ghAuth = lib.hm.dag.entryAfter [ "writeBoundary" ] ''
              if [ -s "${osConfig.sops.secrets."users/${user}/github-token".path}" ]; then
                ${lib.getExe pkgs.gh} auth login --with-token \
                  < ${osConfig.sops.secrets."users/${user}/github-token".path} || true
              fi
            '';
            home.packages = [ pkgs.gh ];

            # Rex's community MCP server returns untrusted content; the dev box
            # keeps it because the Rex login server runs here. The server itself
            # is added by dotfiles' modules/rex.nix, which homeModules.pi does not
            # import, so this flag alone registers nothing on Linux yet.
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
