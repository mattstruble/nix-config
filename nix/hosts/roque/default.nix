{ inputs, ... }:
{
  flake.nixosConfigurations = inputs.self.lib.mkNixos "x86_64-linux" "roque";

  # Files prefixed with _ are excluded from import-tree auto-discovery
  flake.modules.nixos.roque =
    { pkgs, config, ... }:
    let
      # mjolnir's LAN address (UniFi reservation, also this host's k3s join
      # URL): one name for the fact the firewall rule and the agent config
      # both consume. roque's own address is DHCP-assigned — 10.0.0.6 today,
      # pinned in the UniFi client list — and lives where the rule that
      # needs it lives (mjolnir's VXLAN peer).
      mjolnirLanIp = "10.0.0.4";
    in
    {
      imports =
        (with inputs.self.modules.nixos; [
          tier-server
          intel-hardware
          homelab
          k3s
          autoaspm
          devbox
        ])
        ++ [
          (inputs.self.lib.modulesPath + "/installer/scan/not-detected.nix")
          ./_hardware-configuration.nix
          ./_locale.nix
        ];

      boot.loader.systemd-boot.enable = true;
      boot.loader.efi.canTouchEfiVariables = true;
      boot.binfmt.emulatedSystems = [ "aarch64-linux" ];

      networking.hostName = "roque";
      system.stateVersion = "25.05";

      # Off even when the rex slice comes back to this host: homelab pins
      # tailscaled to useRoutingFeatures = "both", which the slice's "client"
      # collides with.
      struble.devbox.tailscale.enable = false;

      # ── k3s agent (the cluster's second node) ───────────────────────────
      # The roborock server is the workload that made the join worth doing:
      # it needs a node that is up when mjolnir is not (driver bumps,
      # reboots), and it needs nothing mjolnir is good at (no GPU, one small
      # stateful pod). The taint keeps everything else off this node —
      # unpinned pods would otherwise be free to land here the moment it
      # joins — and the roborock chart is the only workload that carries the
      # matching toleration.
      services.k3s.enable = true;
      services.k3s.role = "agent";
      services.k3s.serverAddr = "https://${mjolnirLanIp}:6443";
      services.k3s.tokenFile = config.sops.secrets."services/k3s/agent-token".path;
      # The stable `storage` label, the same scheme mjolnir's PVs select on:
      # the roborock PV and its pod both select on it, so a node rename
      # strands both together instead of either alone.
      services.k3s.nodeLabel = [ "storage=roque" ];
      # roque's LAN address (10.0.0.6), a DHCP reservation, consumed by the
      # UniFi DNS record and mjolnir's VXLAN peer rule.
      services.k3s.extraFlags = [ "--node-taint" "dedicated=roborock:NoSchedule" ];

      # Flannel VXLAN between the nodes (UDP 8472, node IP to node IP). The
      # mjolnirLanIp rules cover mjolnir as a source; the pod-CIDR rules
      # cover in-cluster sources whose traffic is not masqueraded.
      # apiserver→kubelet traffic (`kubectl logs`, `exec`, `port-forward`)
      # arrives from mjolnir's NODE address — the server is hostNetwork —
      # and without that rule the one command an operator reaches for when a
      # pod misbehaves hangs until it times out.
      # The node-exporter is hostNetwork too, but Prometheus runs as a pod
      # on mjolnir and pod traffic to roque's LAN address is masqueraded to
      # mjolnir's LAN address, so the scrape arrives from mjolnir, not the
      # pod CIDR; without that rule the kube-prometheus-stack reports the
      # target down (TargetDown) even though the pod is Ready and sits in
      # the Service endpoints.
      # 10.0.0.4 is mjolnir; 10.42.0.0/16 is k3s' default cluster-cidr
      # (services.k3s cluster-cidr is not exposed by the nix k3s module — the
      # same constant the server's oneshot asserts against).
      networking.firewall.extraInputRules = ''
        udp dport 8472 ip saddr ${mjolnirLanIp} accept
        tcp dport 10250 ip saddr ${mjolnirLanIp} accept
        tcp dport 10250 ip saddr 10.42.0.0/16 accept
        tcp dport 9100 ip saddr ${mjolnirLanIp} accept
        tcp dport 9100 ip saddr 10.42.0.0/16 accept
      '';

      environment.systemPackages = with pkgs; [
        pciutils
        glances
        hdparm
        hd-idle
        hddtemp
        smartmontools
        cpufrequtils
        intel-gpu-tools
        powertop
        nfs-utils
        ungoogled-chromium
      ];
    };
}
