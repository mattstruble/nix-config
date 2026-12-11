{ inputs, ... }:
let
  # The sdImage needs the cluster bootstrap age identity
  # (nix/hosts/rpi-cluster-secrets.yaml) at image-build time; `just build-rpi`
  # decrypts it outside the nix sandbox and hands over its path via this
  # variable, which the impure build eval reads. Under pure eval (deploy) it
  # is empty and the sdImage is never built. Without it a burned card cannot
  # decrypt its own user passwords on first boot and no ssh user is ever
  # created — the image is unreachable by any means.
  bootstrapAgeKey = builtins.getEnv "RPI_CLUSTER_AGE_KEY_FILE";

  # The dev-box home out-of-store-links into ~/dotfiles and reads ~/llm-wiki;
  # without them the first home-manager activation hard-fails on the dangling
  # links. Set by scripts/build-rpi-image.sh; empty for a bare nix build.
  dotfilesSrc = builtins.getEnv "RPI_DOTFILES_SRC";
  llmWikiSrc = builtins.getEnv "RPI_LLM_WIKI_SRC";

in
{
  flake.modules.nixos.rpi-hardware =
    { config, lib, ... }:
    {
      imports = [
        (inputs.self.lib.modulesPath + "/installer/scan/not-detected.nix")
        (inputs.self.lib.modulesPath + "/installer/sd-card/sd-image-aarch64.nix")
      ];

      boot.initrd.availableKernelModules = [
        "xhci_pci"
        "usbhid"
      ];
      boot.initrd.kernelModules = [ ];
      boot.kernelModules = [ ];
      boot.extraModulePackages = [ ];

      fileSystems."/" = {
        device = "/dev/disk/by-label/NIXOS_SD";
        fsType = "ext4";
        options = [ "noatime" ];
      };

      swapDevices = [ ];

      # NetworkManager is the single DHCP client here. useDHCP=true pulls in
      # dhcpcd alongside NM on end0, and two clients racing for one lease is
      # what leaves the DHCP server unsure whose hostname to report.
      networking.useDHCP = lib.mkForce false;
      nixpkgs.hostPlatform = lib.mkDefault "aarch64-linux";
      hardware.enableRedistributableFirmware = true;

      boot.loader.grub.enable = false;
      boot.loader.generic-extlinux-compatible.enable = true;

      boot.kernelParams = [
        "cgroup_enable=cpuset"
        "cgroup_enable=memory"
        "cgroup_memory=1"
      ];

      image = {
        baseName = config.networking.hostName;
        fileName = "${config.networking.hostName}.img";
      };

      sdImage = {
        compressImage = false;

        # The root fs is sized to its contents plus a gap; on a 64 GB card that
        # leaves the root partition nearly full from the first deploy. Bake it
        # at 15 GB so a card is usable even if expand-root-partition fails at
        # first boot — which it did, silently, in the pre-NTP window where
        # journald has nothing. The service still grows it to fill the card
        # when it works.
        preBuildCommands = ''
          if [ ! -w "$root_fs" ]; then
            cp --no-preserve=mode "$root_fs" ./root-fs.img
            root_fs=./root-fs.img
          fi
          resize2fs $root_fs 15G
        '';

        populateRootCommands = lib.mkBefore (
          (if bootstrapAgeKey != "" then
            ''
              mkdir -p ./files/var/lib/sops-nix
              install -m 600 ${/. + bootstrapAgeKey} ./files/var/lib/sops-nix/key.txt
            ''
          else
            ''
              echo 'WARNING: RPI_CLUSTER_AGE_KEY_FILE not set — this image cannot decrypt its user passwords on first boot and cannot be sshed into; build it with just build-rpi' >&2
            '')
          + lib.optionalString (dotfilesSrc != "") ''
              mkdir -p ./files/home/mestruble
              cp -a ${dotfilesSrc} ./files/home/mestruble/dotfiles
              cp -a ${llmWikiSrc} ./files/home/mestruble/llm-wiki
              # uid/gid of mestruble on the card; the populate runs as root.
              chown -R 1000:users ./files/home/mestruble
            ''
        );
      };

      networking.firewall.enable = true;
      services.timesyncd.enable = true;
    };
}
