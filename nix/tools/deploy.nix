{ inputs, lib, ... }:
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
  # The host that realises a host's system closure; "" when the host realises
  # its own. The machine running deploy-rs is aarch64-darwin and realises no
  # Linux closure, so deploy-rs builds on the target (remoteBuild = true) —
  # right for the servers, wrong for a Pi 4 taking the dev-box closure (dolt,
  # LSP servers, the pi toolchain) whose `activatable-*` wrapper is itself a
  # Rust build. roque already emulates aarch64-linux through binfmt to build
  # the Pi SD images, so it realises the Pi systems too, and
  # scripts/prebuild-closure.sh pushes each result to its node first.
  # Derived from each host's own system, so a new host adds no entry here.
  flake.deployBuilders = lib.mapAttrs (
    name: _:
    let
      system = inputs.self.nixosConfigurations.${name}.config.nixpkgs.hostPlatform.system;
    in
    { aarch64-linux = "roque"; }.${system} or ""
  ) inputs.self.nixosConfigurations;

  flake.deploy = {
    magicRollback = true;
    remoteBuild = true;
    confirmTimeout = 300;
    tempPath = "/var/tmp";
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
