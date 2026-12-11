{ inputs, ... }:
{
  flake.modules.nixos.devbox =
    { config, lib, ... }:
    let
      cfg = config.struble.devbox;

      # Tailscale Serve forwards to the login server over the tailnet, so the
      # rex slice needs tailscaled as much as the role does.
      tailscaleWanted = cfg.enable || cfg.rex.enable;
    in
    {
      # The module system resolves `imports` before it collects the options a
      # module declares, so gating these on struble.devbox.* recurses.
      imports = [
        inputs.rex.nixosModules.default
        inputs.self.modules.nixos.devbox-home
      ];

      options.struble.devbox = {
        enable = lib.mkEnableOption ''
          the devbox role. The rex, tailscale and humanSetup slices default to
          this, so the role alone is the whole devbox; a fleet host that wants
          one slice takes that slice's own option.'';

        rex = {
          enable = lib.mkOption {
            type = lib.types.bool;
            default = cfg.enable;
            description = ''
              Whether the host runs the Rex login server.

              Takes the tailnet from the tailscale slice, which this one turns
              on by default because Tailscale Serve forwards to a host that is
              already enrolled. A fleet server that is not a devbox takes this
              option alone; one that enrols itself turns `tailscale.enable`
              off.'';
          };

          account = lib.mkOption {
            type = lib.types.str;
            default = "mestruble";
            description = ''
              The operating system account the Rex login server starts a server
              as. The Rex module writes the account into its policy but does not
              create it; the account comes from the user modules.'';
          };

          principal = lib.mkOption {
            type = lib.types.str;
            default = "tailscale:mattstruble@github";
            description = ''
              The principal key that grants a caller this account, in the form
              Rex's login server matches against the tailnet peer.

              The default has never been checked against a live tailnet. A key
              that does not match what tailscaled reports admits nobody, and
              only a login attempt on the host shows that, so the value is an
              option rather than a literal.'';
          };
        };

        tailscale.enable = lib.mkOption {
          type = lib.types.bool;
          default = tailscaleWanted;
          description = ''
            Whether the host joins the tailnet as a client, with the firewall
            trust that mode needs. The role and the rex slice both default it
            on: Serve reaches the login server only over the tailnet.

            A host that configures tailscale itself turns this off and keeps
            its own settings: the slice writes the same firewall and tailscaled
            options.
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

            The ~/dotfiles clone and the litellm key secret have to exist before
            the first activation: the out-of-store links dangle without the
            clone, and models.json names a file sops-nix only writes at
            activation.
          '';
        };
      };

      config = lib.mkMerge [
        # The nightly is broken fleet-wide: nix-settings has autoUpgrade `git
        # pull` /etc/nixos and reboot the host; a dev box is updated by
        # deploy-rs. Priority 90, not mkDefault — mkDefault loses to the plain
        # assignment nix-settings makes. 90 loses only to mkForce, so a host
        # opts back in with `lib.mkForce true`; a plain assignment there does
        # not win. Gated on the role, not a slice: the rex slice alone keeps
        # the nightly.
        (lib.mkIf cfg.enable {
          system.autoUpgrade.enable = lib.mkOverride 90 false;

          # Rex starts a session as the account named in its own policy and a
          # model drives that session, so root on this host must need the
          # interactive password the agent has none of. The fleet's passwordless
          # rule stays for every other host.
          # The fleet grant is emptied via the named option, NOT by overriding
          # extraRules: nixpkgs' root and wheel ALL rules live in that same
          # list, and an override would delete them with it. deploy-rs
          # activates a generation by running
          # `sudo -u root <store-path>/activate-rs activate|wait` as the ssh
          # user, so that one call is passwordless. Store paths are root-owned
          # and immutable and mestruble is not a trusted user here, so nothing
          # mestruble can create matches the rule. Plain assignment, so this
          # list MERGES with nixpkgs' defaults instead of replacing them.
          # deploy-rs also confirms a deployment by root-removing its canary
          # (`rm /var/tmp/deploy-rs-canary-<32-char-hash>`) — covered by 32
          # single-character wildcards: the tail length is fixed, so no longer
          # argument can ever match, and a store hash is exactly that long.
          struble.passwordlessSudo.users = [ ];
          security.sudo.extraRules = [
            {
              users = [ "mestruble" ];
              commands = [
                {
                  command = "/nix/store/*/activate-rs";
                  options = [ "NOPASSWD" ];
                }
                {
                  command = "/run/current-system/sw/bin/rm /var/tmp/deploy-rs-canary-????????????????????????????????";
                  options = [ "NOPASSWD" ];
                }
              ];
            }
          ];
        })

        (lib.mkIf cfg.rex.enable {
          services.rex.loginServer = {
            enable = true;
            # systemd holds the socket, so the first `rex` connect starts the
            # login server and an idle devbox runs no root process.
            socketActivation = true;
            tailscaleServe.enable = true;
            accounts.${cfg.rex.account}.principals = [ cfg.rex.principal ];
          };
        })

        (lib.mkIf (tailscaleWanted && cfg.tailscale.enable) {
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
