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
        # deploy-rs's tempPath (nix/tools/deploy.nix) must pre-exist for the
        # activation waiter's inotify watch, and it must be root-owned 0700
        # for the canary rm rule to be safe.
        systemd.tmpfiles.rules = [
          "d /var/lib/deploy-rs 0700 root root -"
        ];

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
                # root-removing its canary from the tempPath set in
                # nix/tools/deploy.nix I know two things about this grant:
                # any store path named activate-rs matches the first rule, so
                # it is root for a session that can plant one (nix-store
                # --add needs only daemon access) — I accept that residual on
                # the dev box because the same session can already reach the
                # targets it deploys to. And the rm rule is safe only because
                # tempPath is /var/lib/deploy-rs, root-owned 0700: sudo
                # matches arguments without FNM_PATHNAME, so a ? here matches
                # /, and in a world-writable dir a symlink would ride it.
                # The cancel marker has no automated consumer (activate-rs
                # removes its own), so there is no rule for it; leftovers are
                # a sudo rm with the password.
                {
                  users = [ "mestruble" ];
                  commands = [
                    {
                      command = "/nix/store/*/activate-rs";
                      options = [ "NOPASSWD" ];
                    }
                    {
                      command = "/run/current-system/sw/bin/rm /var/lib/deploy-rs/deploy-rs-canary-????????????????????????????????";
                      options = [ "NOPASSWD" ];
                    }
                    # Bridge rule: the old tempPath, until the generation with
                    # the /var/lib path above is live. Dropped next commit.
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
