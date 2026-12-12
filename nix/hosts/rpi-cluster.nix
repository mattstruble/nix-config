{ inputs, lib, ... }:
let
  # A Pi's role — not its name — decides what it imports beyond the server
  # tier, and the role carries its own toggles.
  roles = with inputs.self.modules.nixos; {
    devbox = {
      imports = [
        devbox
        beads-dolt
      ];

      struble.devbox.enable = true;
      struble.devbox.rex.enable = true;
      services.beads-dolt-server.enable = true;
    };
  };

  hostRoles = {
    sevro = [ "devbox" ];
    thistle = [ "devbox" ];
    pebble = [ "devbox" ];
    clown = [ "devbox" ];
  };

  mkRpiModules = name: {
    ${name} = {
      imports =
        (with inputs.self.modules.nixos; [
          tier-server
          rpi-hardware
        ])
        ++ map (role: roles.${role}) hostRoles.${name};

      networking.hostName = name;
      system.stateVersion = "25.05";
    };
  };

in
{
  flake.modules.nixos = lib.mkMerge (map mkRpiModules (lib.attrNames hostRoles));
  flake.nixosConfigurations = lib.mkMerge (
    map (name: inputs.self.lib.mkNixos "aarch64-linux" name) (lib.attrNames hostRoles)
  );
}
