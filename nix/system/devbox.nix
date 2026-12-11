{ inputs, ... }:
{
  flake.modules.nixos.devbox =
    { config, lib, ... }:
    let
      cfg = config.struble.devbox;

      # I need tailscaled for Serve to reach the login server, so the rex
      # slice turns the tailscale slice on by default.
      tailscaleWanted = cfg.enable || cfg.rex.enable;
    in
    {
      # The module system collects a module's options before resolving its
      # imports; gating these on struble.devbox.* recurses.
      imports = [
        inputs.rex.nixosModules.default
        inputs.self.modules.nixos.devbox-home
      ];

      options.struble.devbox = {
        enable = lib.mkEnableOption ''
          the devbox role. The rex, tailscale and humanSetup slices default to
          this, so the role alone is the whole devbox; a fleet host that wants
          one slice takes that slice's own option.'';

        rex.enable = lib.mkOption {
          type = lib.types.bool;
          default = cfg.enable;
          description = ''
            Whether the host runs the Rex login server. Defaults the tailscale
            slice on (Serve needs it); a host that enrols itself turns
            tailscale.enable off.'';
        };

        rex.account = lib.mkOption {
          type = lib.types.str;
          default = "mestruble";
          description = ''
            The account the login server starts sessions as. Rex writes it
            into its policy but does not create it.'';
        };

        rex.principal = lib.mkOption {
          type = lib.types.str;
          default = "tailscale:mattstruble@github";
          description = ''
            The tailnet identity that may reach this account. A mismatch
            admits nobody and only a login attempt shows it, so it is an
            option, not a literal.'';
        };

        tailscale.enable = lib.mkOption {
          type = lib.types.bool;
          default = tailscaleWanted;
          description = ''
            Whether the host joins the tailnet as a client. A host that
            configures tailscale itself turns this off; the slice writes the
            same firewall and tailscaled options.
          '';
        };

        humanSetup.enable = lib.mkOption {
          type = lib.types.bool;
          default = cfg.enable;
          description = ''
            Whether the devbox composes the interactive user's home: the pi
            agent from the dotfiles flake, its model gateway, and the Rex
            config file it reads. The nix-config shell and editor modules come
            with the server tier, not with this option.

            The ~/dotfiles clone and the litellm key secret have to exist
            before the first activation: the out-of-store links dangle without
            the clone, and models.json names a file sops-nix only writes at
            activation.
          '';
        };
      };

      config = lib.mkMerge [
        # The nightly is broken (nix-settings pulls /etc/nixos and reboots); a
        # dev box is updated by deploy-rs. mkOverride 90 so a host opts back
        # in with mkForce true, which still wins. The rex slice alone keeps
        # the nightly.
        (lib.mkIf cfg.enable {
          system.autoUpgrade.enable = lib.mkOverride 90 false;
          struble.passwordlessSudo.users = [ ];
        })

        (lib.mkIf cfg.rex.enable {
          services.rex.loginServer = {
            enable = true;
            # The first `rex` connect starts the server; an idle devbox runs
            # no root process.
            socketActivation = true;
            tailscaleServe.enable = true;
            accounts.${cfg.rex.account}.principals = [ cfg.rex.principal ];
          };
        })

        (lib.mkIf (tailscaleWanted && cfg.tailscale.enable) {
          # tailscaled picks its own firewall backend; these hosts carry
          # nftables only, so I pin it.
          systemd.services.tailscaled.serviceConfig.Environment = [
            "TS_DEBUG_FIREWALL_MODE=nftables" # pragma: allowlist secret
          ];

          networking.nftables.enable = true;

          networking.firewall = {
            trustedInterfaces = [ config.services.tailscale.interfaceName ];
            allowedUDPPorts = [ config.services.tailscale.port ];
          };

          services.tailscale = {
            enable = true;
            useRoutingFeatures = "client";
          };
        })
      ];
    };
}
