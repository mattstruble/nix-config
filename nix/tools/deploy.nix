{ inputs, ... }:
let
  mkDeploy = hostname: arch: {
    hostname = hostname;
    profiles.system = {
      user = "root";
      sshUser = "mestruble";
      sshOpts = [
        "-o"
        "ControlMaster=no"
        "-o"
        "ControlPath=none"
      ];
      path = inputs.deploy-rs.lib.${arch}.activate.nixos inputs.self.nixosConfigurations.${hostname};
    };
  };
in
{
  flake.deploy = {
    magicRollback = true;
    remoteBuild = true;
    # A first activation on a fresh card installs the pi npm packages
    # on-card, far past the 300s this used to default to.
    activationTimeout = 10800;
    confirmTimeout = 7200;
    # Root-owned, 0700, created by activate-rs itself: the canary rules in
    # security.nix must never match a path a non-root user could plant.
    tempPath = "/var/lib/deploy-rs";
    nodes = {
      roque = mkDeploy "roque" "x86_64-linux";
      mjolnir = mkDeploy "mjolnir" "x86_64-linux" // {
        magicRollback = false;
      };
      sevro = mkDeploy "sevro" "aarch64-linux";
      thistle = mkDeploy "thistle" "aarch64-linux";
      pebble = mkDeploy "pebble" "aarch64-linux";
      clown = mkDeploy "clown" "aarch64-linux";
    };
  };
}
