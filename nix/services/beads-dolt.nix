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

      # The account whose home holds the Dolt data directory. bd reaches the
      # server as root with an empty password — dolt's default for a fresh data
      # dir — so no credential is configured here or on the Mac.
      user = "mestruble";

      # dotfiles' modules/beads-dolt.nix is the module of record for the port
      # and the data directory, and its activation is what writes the port file
      # bd reads (~/.beads/shared-server/dolt-server.port); a port changed on
      # this host alone leaves bd asking a server that is not listening. That
      # option arrives with dotfiles' homeModules.pi, which only the humanSetup
      # slice imports — the same activation this unit already Requires.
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
        # bd refuses a Dolt older than the 2.6.0 its embedded engine pins, and
        # nixpkgs lags behind that; the overlay pins the tag bd embeds.
        nixpkgs.overlays = [ inputs.dotfiles.overlays.dolt ];

        systemd.services.beads-dolt-server = {
          description = "Beads Dolt server";

          # The data directory and the port file bd reads are both written by
          # home-manager's activation for this account, so the server waits for
          # that unit rather than racing it.
          requires = [ "home-manager-${user}.service" ];
          after = [
            "home-manager-${user}.service"
            "network.target"
          ];
          wantedBy = [ "multi-user.target" ];

          serviceConfig = {
            # DynamicUser cannot own files in a home that belongs to a real
            # account, and dolt writes throughout the data directory.
            User = user;
            ExecStart = "${pkgs.dolt}/bin/dolt " + lib.concatStringsSep " " serverArgs;
            # No WatchdogSec: dolt 2.6.0 never calls sd_notify, so a watchdog
            # would expire on a healthy server and kill it as a hung one.
            Restart = "on-failure";
            # systemd restarts 100ms after a death, and a data dir that will not
            # open fails at once, so without this a bad directory spins the unit.
            # No stop timeout is set either: an idle 2.6.0 server was measured to
            # exit a second after SIGTERM, far inside systemd's 90s default.
            RestartSec = "5s";
          };
        };
      };
    };
}
