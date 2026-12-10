{ inputs, lib, ... }:
{
  flake.modules.nixos.security =
    { config, lib, ... }:
    {
      # The fleet's passwordless grant, named so a host can empty it: an
      # `extraRules` override cannot remove this rule without also deleting
      # nixpkgs' own root/wheel defaults, which live in the same list.
      options.struble.passwordlessSudo.users = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = [ "mestruble" ];
        description = ''
          Users who may sudo as root without a password. These users still
          need the password for anything a host's own rules narrow.'';
      };

      config = {
        security = {
          doas.enable = lib.mkDefault false;
          sudo = {
            enable = lib.mkDefault true;
            wheelNeedsPassword = lib.mkDefault true;
            extraRules = lib.mkIf (config.struble.passwordlessSudo.users != [ ]) [
              {
                users = config.struble.passwordlessSudo.users;
                commands = [
                  { command = "ALL"; options = [ "NOPASSWD" ]; }
                ];
              }
            ];
          };
        };
      };
    };
}
