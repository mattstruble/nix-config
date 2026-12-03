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
      system.autoUpgrade = {
        enable = true;
        flake = "/etc/nixos#${config.networking.hostName}";
        flags = [ "-L" ];
        dates = "Sat *-*-* 02:30:00";
        allowReboot = true;
      };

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
