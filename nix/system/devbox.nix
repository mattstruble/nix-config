{ ... }:
{
  flake.modules.nixos.devbox =
    { config, lib, ... }:
    let
      cfg = config.struble.devbox;
    in
    {
      options.struble.devbox = {
        enable = lib.mkEnableOption ''
          the devbox role. The tailscale and humanSetup slices default to this,
          so the role alone is the whole devbox; a fleet host that wants one
          slice takes that slice's own option.'';

        rex.enable = lib.mkEnableOption ''
          Rex. Independent of the role toggle: a fleet server is reachable over
          Rex without being a devbox.'';

        tailscale.enable = lib.mkOption {
          type = lib.types.bool;
          default = cfg.enable;
          description = ''
            Whether the host joins the tailnet as a client, with the firewall
            trust that mode needs.

            A host that configures tailscale itself turns this off and keeps
            its own settings: the slice writes the same firewall and tailscaled
            options.
          '';
        };

        humanSetup.enable = lib.mkOption {
          type = lib.types.bool;
          default = cfg.enable;
          description = ''
            Whether the devbox composes the interactive user's home: the
            nix-config shell, the editor modules, the dotfiles modules.

            Nothing is wired to this option yet.
          '';
        };
      };

      config = lib.mkMerge [
        # Gated on the role, not on a slice: a host that takes only the rex
        # slice keeps the fleet's nightly upgrade.
        (lib.mkIf cfg.enable {
          system.autoUpgrade.enable = lib.mkForce false;
        })

        (lib.mkIf (cfg.enable && cfg.tailscale.enable) {
          # tailscaled chooses the firewall backend itself; these hosts carry
          # nftables only, so the choice is pinned rather than detected.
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
