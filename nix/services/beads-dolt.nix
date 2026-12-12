{ inputs, ... }:
{
  flake.modules.nixos.beads-dolt =
    {
      config,
      lib,
      pkgs,
      ...
    }:
    let
      cfg = config.services.beads-dolt-server;

      # bd reaches the server as root with an empty password — dolt's default
      # for a fresh data dir — so no credential is configured here or on the
      # Mac.
      user = "mestruble";

      # dotfiles' modules/beads-dolt.nix owns the port and data dir and writes
      # the port file bd reads; a port changed here alone leaves bd asking a
      # server that is not listening. The option arrives with homeModules.pi,
      # imported only by the humanSetup slice this unit Requires.
      serverArgs =
        config.home-manager.users.${user}.services.beads-dolt.serverArgs or (throw ''
          services.beads-dolt-server renders its command line from
          config.home-manager.users.${user}.services.beads-dolt.serverArgs, which
          is absent here. It is declared by dotfiles' homeModules.pi, imported by
          struble.devbox.humanSetup.enable.'');
    in
    {
      options.services.beads-dolt-server = {
        enable = lib.mkEnableOption ''
          the beads Dolt server bd shares: `dolt sql-server` on loopback, over
          the data directory in that account's home'';
      };

      config = lib.mkIf cfg.enable {
        # bd refuses a Dolt older than 2.6.0 and nixpkgs lags; the overlay
        # pins the tag bd embeds.
        nixpkgs.overlays = [ inputs.dotfiles.overlays.dolt ];

        systemd.services.beads-dolt-server = {
          description = "Beads Dolt server";

          # home-manager's activation writes the data dir and the port file.
          requires = [ "home-manager-${user}.service" ];
          after = [
            "home-manager-${user}.service"
            "network.target"
          ];
          wantedBy = [ "multi-user.target" ];

          serviceConfig = {
            # DynamicUser cannot own files in a real account's home.
            User = user;
            # escapeShellArgs: systemd re-splits ExecStart on whitespace, so
            # an unquoted element with a space silently becomes two args.
            ExecStart = "${lib.getExe pkgs.dolt} ${lib.escapeShellArgs serverArgs}";
            # No WatchdogSec: dolt 2.6.0 never calls sd_notify, so a watchdog
            # kills a healthy server. No stop timeout: an idle server exits a
            # second after SIGTERM, far inside the 90s default.
            Restart = "on-failure";
            # A data dir that will not open fails at once; without this the
            # unit spins at systemd's 100ms default.
            RestartSec = "5s";
          };
        };
      };
    };
}
