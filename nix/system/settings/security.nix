{ inputs, lib, ... }:
{
  flake.modules.nixos.security =
    { config, lib, ... }:
    {
      # Passwordless sudo per host; I default to none, because a
      # passwordless-ALL rule on any host a dev-box ssh key can reach is root
      # for whoever holds that key. The deploy-rs scoping below is what every
      # host gets instead.
      options.struble.passwordlessSudo.users = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = [ ];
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
            extraRules =
              lib.optionals (config.struble.passwordlessSudo.users != [ ]) [
                {
                  users = config.struble.passwordlessSudo.users;
                  commands = [
                    { command = "ALL"; options = [ "NOPASSWD" ]; }
                  ];
                }
              ]
              ++ [
                # deploy-rs runs, as the ssh user: `sudo -u root
                # <store>/activate-rs activate|wait`, then confirms by
                # root-removing its canary. The canary's 32 single-character
                # wildcards match the nix base32 hash exactly and nothing
                # longer, so no other rm rides them.
                {
                  users = [ "mestruble" ];
                  commands = [
                    {
                      command = "/nix/store/*/activate-rs";
                      options = [ "NOPASSWD" ];
                    }
                    # A dropped connection leaves deploy-rs's cancel marker
                    # behind, and a stale marker cancels the next deploy of
                    # the same closure before it starts.
                    {
                      command = "/run/current-system/sw/bin/rm /var/tmp/deploy-rs-cancel-????????????????????????????????";
                      options = [ "NOPASSWD" ];
                    }
                    {
                      command = "/run/current-system/sw/bin/rm /var/tmp/deploy-rs-canary-????????????????????????????????";
                      options = [ "NOPASSWD" ];
                    }
                  ];
                }
              ];
          };
        };
      };
    };
}
