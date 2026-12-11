{ inputs, ... }:
{
  flake.modules.nixos.nix-settings =
    { config, lib, ... }:
    {
      boot.tmp.useTmpfs = true;
      time.timeZone = "America/New_York";
      systemd.services.nix-daemon.environment.TMPDIR = "/var/tmp";

      systemd.services.nixos-upgrade.preStart = ''
        cd /etc/nixos
        chown -R root:root .
        git pull
      '';
      # Broken and off fleet-wide (2026-12-02): the upgrade rebuilds from
      # /etc/nixos after a `git pull`, a second update path that drifts from
      # what deploy-rs deployed, and allowReboot reboots hosts with live
      # sessions. deploy-rs is the only update path; re-enable deliberately
      # per host if ever wanted.
      system.autoUpgrade.enable = false;

      nix.gc = {
        automatic = true;
        dates = "weekly";
        options = "--delete-older-than 30d";
      };
      nix.optimise.automatic = true;
      nix.optimise.dates = [ "weekly" ];

      nix.settings.experimental-features = lib.mkDefault [
        "nix-command"
        "flakes"
      ];

      # The sandbox bind of /resolv.conf fails every sandboxed build when the
      # file is absent — it only exists on the older hosts because it was
      # provisioned by hand. tmpfiles type f leaves those hand-made symlinks
      # alone and creates the file where nothing provisioned it yet (fresh
      # sd images); the content is never used because sandboxed builds have
      # no network.
      nix.settings.extra-sandbox-paths = [ "/resolv.conf" ];
      systemd.tmpfiles.rules = [ "f /resolv.conf 0444 root root - nameserver 10.0.0.1" ];

      nixpkgs = {
        config = {
          allowUnfree = true;
          allowUnfreePredicate = (_: true);
        };
      };
    };
}
