{ inputs, ... }:
let
  lib = inputs.nixpkgs.lib;

  # The two facts about the household the panel cannot be drawn without, and
  # the only two that identify it: where its place is, and the address of the
  # private calendar it reads. They live in sops and nowhere else — not in a
  # values file, not in a ConfigMap, not in a rendered manifest. A Google
  # Calendar secret address authenticates by possession alone, so the URL *is*
  # the credential, and a ConfigMap would hand it to anyone who can read the
  # namespace.
  #
  # One list, three consumers: the sops secret names, the keys of the Secret
  # the render pod reads through `envFrom`, and the `secret.keys` the chart
  # checks every `secretKeyRef` against. The Secret key is the sops name upper-
  # cased with underscores, so the key in the Secret is the variable the
  # pipeline reads: `calendar-feeds` is `FORECATS_CALENDAR_FEEDS`, the name
  # `forecats_pipeline.pipeline` refuses without. Renaming one side alone gives
  # a pod that runs with no calendar and says nothing.
  #
  # So the list holds only keys something reads, and every one of them is read
  # by the forecats chart: `calendar-feeds` reaches the nightly as the variable
  # `forecats_pipeline.pipeline` refuses without, and the three place values are
  # the `--latitude`/`--longitude`/`--timezone` flags the same command is built
  # from. A key that stops being consumed belongs off this list, not on it: every
  # key here is a value the deploy reads before it applies anything, which is how
  # three unread keys once got as far as stopping the namespaces that do not read
  # them.
  #
  # Hoisted out of the module below so the check at the foot of this file
  # asserts on the same text the Secret is rendered from, not a second copy.
  forecatsSecret = {
    name = "forecats-secrets";
    keys = [
      "calendar-feeds"
      "gateway-key"
      "place-latitude"
      "place-longitude"
      "place-timezone"
    ];
  };
  forecatsSopsName = key: "services/forecats/${key}";
  forecatsEnvName = key: "FORECATS_${lib.toUpper (lib.replaceStrings [ "-" ] [ "_" ] key)}";
  # Every value is a placeholder. The activation script substitutes the
  # decrypted sops values, base64-encoded, into this document at deploy time,
  # so the store holds the shape of the Secret and none of its contents.
  forecatsSecretText = ''
    # Generated from `forecatsSecret` in nix/services/k3s.nix, which also owns
    # the sops secret names these placeholders are filled from.
    #
    # No namespace: the apply pass supplies it with -n.
    apiVersion: v1
    kind: Secret
    metadata:
      name: ${forecatsSecret.name}
    type: Opaque
    data:
  '' + lib.concatMapStrings (key: "  ${forecatsEnvName key}: \"$" + "{${forecatsEnvName key}_B64}\"\n") forecatsSecret.keys;

  # The forecats namespace, the account the nightly render runs as, and the three
  # volumes it writes or reads. Same rule as the wiki's storage below: a host fact
  # is written once here and read by everything that has to agree with it — the PVs
  # the module generates, the claims that bind them, the host directories tmpfiles
  # creates, the values the chart renders with, and the environment the render
  # process starts with — and nothing else in this repo connects them. Each drift
  # is quiet: a pod running as an id that cannot write the directory it mounts, a
  # claim that cannot bind its pre-bound PV and sits Pending on an event that names
  # no file, a render reading the directory a moved volume left behind.
  #
  # Hoisted out of the module because the pipeline package is built in `perSystem`,
  # where no module config is in scope: `flake.forecatsStorage` is how that package
  # learns the two directories its wrapper exports, so no Python file holds a
  # second copy of a path this declaration owns.
  forecatsStorage = {
    namespace = "forecats";
    # 982 is unassigned on mjolnir; 983 is the wiki's BookStack account.
    uid = 982;
    gid = 982;
    # One entry per volume. The storage class and the claim name are both the
    # attribute name prefixed with the app, so the PV, the claim that binds it
    # and the values the chart reads cannot name different objects. The attribute
    # name itself reaches the chart as a volume's `name`, which is how a template
    # asks for the photos volume without spelling a claim name.
    volumes = {
      panels = {
        hostPath = "/var/lib/forecats/panels";
        size = "10Gi";
        # The nightly job writes here and whatever serves forecats.mjolnir reads
        # it. A claim binds only a PV listing every mode it asks for, so both
        # modes are listed rather than the one the first consumer wants.
        accessModes = [ "ReadWriteOnce" "ReadWriteMany" ];
        # The render pod writes here, so the host directory belongs to the pod's
        # uid: the policy that keeps these pods non-root also forbids the chown
        # initContainer that would otherwise set that ownership.
        writable = true;
        createDirectory = true;
      };
      weights = {
        # Ordinary host data, deliberately not a store path: nix garbage collected
        # the glibc out from under a hand-built sd-cli, and the weights survived
        # precisely because they are not in the store.
        hostPath = "/var/lib/llama-models/h3image";
        # 17.9 GB sits there today. A static PV's capacity is only compared against
        # the claim's request, so it is headroom, not a reservation.
        size = "20Gi";
        accessModes = [ "ReadOnlyMany" ];
        writable = false;
        createDirectory = true;
      };
      photos = {
        hostPath = "/var/lib/forecats/photos";
        size = "2Gi";
        accessModes = [ "ReadOnlyMany" ];
        writable = false;
        createDirectory = true;
      };
      # Quoted because the attribute name becomes a Kubernetes name: the claim is
      # `forecats-nix-store`, and RFC 1123 has no upper case.
      "nix-store" = {
        # The nightly runs the pipeline this repository builds and a container
        # starts from an image, so the store is mounted the way the ai chart mounts
        # it: read-only, over the same path it has on the host, which is what lets
        # a nix-built binary find its own dependencies. The mount point is the host
        # path for the same reason it is for the two inputs above — the pipeline
        # wrapper exports the directory it was built with, and a pod that mounted
        # it anywhere else would have to name that path itself.
        hostPath = "/nix/store";
        size = "100Gi";
        accessModes = [ "ReadOnlyMany" ];
        writable = false;
        # Nix owns this directory and its modes: a tmpfiles rule here would take
        # ownership of the whole store off the package manager.
        createDirectory = false;
      };
    };
  };

  # k8s/ lives at the repo root; this module is in nix/services/. Hoisted out of
  # the module so the check at the foot of the file is given the same tree the
  # render derivations are, rather than a second copy of the path to it.
  k8sDir = ../../k8s;

  # Kinds a prune pass may delete. kubectl's default allowlist has no CRs, so
  # the monitoring.coreos.com kinds must be listed. Nor a CronJob: a kind
  # missing here is never pruned, so a CronJob deleted from a chart keeps
  # firing from the cluster with nothing left in the repo that owns it. Role
  # and RoleBinding are the same class, and the claimer pair is why lingering
  # is not an acceptable state: the binding reaches across namespaces at a
  # ServiceAccount nix renders, so once the claimer stops being rendered the
  # cluster keeps a delete on the fleet's Deployments that no later generation
  # can revoke.
  #
  # kubectl matches an entry on group/version/Kind exactly, so an entry whose
  # group is spelled differently from the apiVersion a manifest writes never
  # matches, and the kind it names is then never pruned.
  #
  # Hoisted out of the module so the apply script's array and the check at the
  # foot of the file read one list.
  pruneAllowlist = [
    "core/v1/ConfigMap" "core/v1/Secret" "core/v1/Service" "core/v1/PersistentVolumeClaim" "core/v1/Pod" "core/v1/Endpoints"
    # The kubelet-monitoring ServiceAccount joins the monitoring prune pass,
    # where a missing entry would leave a deleted SA standing; the local PVs
    # and the nvidia RuntimeClass are applied by k3s' manifest loader, and are
    # listed because the repo owns them and a kind missing here is never
    # pruned by any pass.
    "core/v1/PersistentVolume" "core/v1/ServiceAccount" "node.k8s.io/v1/RuntimeClass"
    "apps/v1/Deployment" "apps/v1/DaemonSet" "apps/v1/StatefulSet" "apps/v1/ReplicaSet"
    "batch/v1/Job" "batch/v1/CronJob" "networking.k8s.io/v1/Ingress" "networking.k8s.io/v1/NetworkPolicy"
    "rbac.authorization.k8s.io/v1/ClusterRole" "rbac.authorization.k8s.io/v1/ClusterRoleBinding"
    "rbac.authorization.k8s.io/v1/Role" "rbac.authorization.k8s.io/v1/RoleBinding"
    "admissionregistration.k8s.io/v1/ValidatingWebhookConfiguration" "admissionregistration.k8s.io/v1/MutatingWebhookConfiguration"
    "monitoring.coreos.com/v1/PrometheusRule" "monitoring.coreos.com/v1/ServiceMonitor" "monitoring.coreos.com/v1/Prometheus" "monitoring.coreos.com/v1/Alertmanager" "monitoring.coreos.com/v1/PodMonitor"
    # The forecats panel's client allowlist
    # (k8s/apps/forecats/templates/middleware.yaml) is a traefik Middleware: a
    # routing decision a deleted chart must not keep imposing on the edge. It is
    # here for the same reason every other CR kind is — kubectl's default
    # allowlist has no CRs at all.
    "traefik.io/v1alpha1/Middleware"
    # The wildcard cert's three objects (k8s/manifests/wildcard-cert.yaml) are CR
    # instances the apply passes own, so they join the allowlist for the same
    # reason: a kind missing here is never pruned, and removing the feature from
    # the repo would leave it in the cluster. The cert-manager CRDs stay out —
    # server-side applied with the managed label only, never pruned — as do
    # cert-manager's output Secret, which carries no managed label and so is
    # outside every prune selector.
    "cert-manager.io/v1/ClusterIssuer" "cert-manager.io/v1/Certificate" "traefik.io/v1alpha1/TLSStore"
  ];
in
{
  # How the pipeline package reaches the declaration above: its wrapper exports the
  # two `hostPath`s, and nothing else of this reaches Python.
  flake.forecatsStorage = forecatsStorage;

  flake.modules.nixos.k3s =
    {
      config,
      lib,
      pkgs,
      ...
    }:
    let
      cfg = config.services.k3s;
      # k3s' default cluster-cidr. The nix k3s module exposes no cluster-cidr
      # option, so this literal is the single source of truth for both the
      # nftables rule below and the activation script's divergence check.
      clusterCidr = "10.42.0.0/16";
      # roque's LAN address (UniFi DHCP reservation), the VXLAN + kubelet
      # peer in the server firewall rule below. 10.0.0.4 (mjolnir) is named
      # in roque's config beside its own consumers.
      roqueLanIp = "10.0.0.6";
      # nvidia-container-runtime in CDI mode: reads the host's nvidia CDI spec
      # (which carries the nix-store driver-lib mounts + the nvidia-cdi-hook) and
      # injects the GPU selected by NVIDIA_VISIBLE_DEVICES. The hook-mode runtime
      # is unusable here (it needs nvidia-ctk inside the container, which the nix
      # store doesn't provide). Lives in the toolkit's `tools` output.
      nvidiaRuntime = "${pkgs.nvidia-container-toolkit.tools}/bin/nvidia-container-runtime.cdi";
      # Values overlay carrying the store path of the strata bundle THIS config
      # builds. Injected into the chart render above, so the pod's bundle path is
      # produced by the build instead of transcribed into a values file.
      #
      # Why that matters more than it looks. While the path was a literal in
      # k8s/apps/ai/values/, nothing in the Nix graph referenced the bundle: a
      # system generation is NOT a reference to paths merely mentioned in its
      # scripts (verified - nix-store -q --references on the last two system
      # profiles showed zero strata hits). Three separate mechanisms existed to
      # work around that one omission: a hand-maintained pin that drifted
      # silently, a CI job to notice the drift, and a manual GC root to stop the
      # path being collected out from under a running pod. The bundle is retained
      # because `system.build.strata` is in the toplevel closure (not because the
      # path flows through the render — a store path in a derivation's output is
      # not a GC reference), so a rollback still has the bundle its pod was built
      # against.
      #
      # Empty on hosts that build no strata bundle; the chart then refuses to
      # render a strata model rather than mounting an empty path.
      strataBundleValuesText = ''
        strataBundle: ${builtins.unsafeDiscardStringContext cfg.aiChart.strataBundle}
        strataQ4Bundle: ${builtins.unsafeDiscardStringContext cfg.aiChart.strataQ4Bundle}
      '';
      # Same rule for the swap head-end bundle (llama-swap + swapk8s): retained
      # because `system.build.swapHeadEnd` is in the toplevel closure, so the
      # generation that produced it - and the one before it, which is what a
      # rollback needs - both keep it. Empty means this host builds no head-end,
      # and the chart renders none.
      #
      # `cardClaimer` is the identity a `swapk8s claim` runs as. The ai chart needs
      # it because a claim takes a busy card by deleting the Deployment of the model
      # that holds it, and that grant can only be made where the fleet lives: the
      # fleet's namespace ends up with a Role bound to a service account in another
      # one, and two charts cannot each hold their own copy of the name.
      headEndValuesText = ''
        headEnd:
          bundle: ${builtins.unsafeDiscardStringContext cfg.aiChart.headEndBundle}
          specsConfigMap: ${swapk8sSpecsName}
          cardClaimer:
            namespace: ${forecatsNamespace}
            serviceAccount: ${forecatsClaimerServiceAccount}
      '';
      # The wiki's numeric ids, volume size and host path exist once, here. The
      # chart reads them by --set, the host directories by tmpfiles below, and
      # the static PV by generation — three consumers in three languages (helm,
      # systemd, k3s' manifest loader) that nothing else connects. Drift is
      # quiet in both directions: a pod running as an id that cannot write the
      # directory it mounts, and a claim larger than its pre-bound PV sitting
      # Pending with an event that names no file.
      wikiStorage = {
        hostPath = "/var/lib/wiki";
        # 983 is unassigned on mjolnir; 999 is the image's own user.
        bookstackUid = 983;
        bookstackGid = 983;
        databaseUid = 999;
        databaseGid = 999;
        size = "10Gi";
        storageClass = "wiki-data";
        claimName = "wiki-data";
        claimNamespace = "wiki";
      };
      # The `bookstack` Secret's keys, in one place. The shell variable, the sops
      # path, the 0600 temp file and the --from-file argument are each derived
      # from the key, and the same list reaches the chart as `secret.keys`, where
      # every secretKeyRef is a lookup that fails the render when the key is
      # absent. A key the chart references and this module does not create is a
      # render error, not a pod wedged in CreateContainerConfigError.
      wikiSecretKeys = [ "APP_KEY" "DB_PASSWORD" "OIDC_CLIENT_ID" "OIDC_CLIENT_SECRET" ];
      # The sops secret name and the temp file name are both the key lower-cased
      # with hyphens.
      wikiSecretName = key: lib.replaceStrings [ "_" ] [ "-" ] (lib.toLower key);
      wikiSecretReads = lib.concatMapStringsSep "\n"
        (k: ''${"WIKI_${k}"}="$(cat ${config.sops.secrets."services/wiki/${wikiSecretName k}".path})"'')
        wikiSecretKeys;
      wikiSecretSentinelPairs = lib.concatMapStringsSep " "
        (k: "\"${wikiSecretName k}:$WIKI_${k}\"")
        wikiSecretKeys;
      wikiSecretFiles = lib.concatMapStringsSep "\n"
        (k: "    printf '%s' \"$WIKI_${k}\" > \"$T/secret-wiki-${wikiSecretName k}\"")
        wikiSecretKeys;
      wikiSecretFromArgs = lib.concatStrings (map
        (k: " \\\n                    --from-file=${k}=\"$T/secret-wiki-${wikiSecretName k}\"")
        wikiSecretKeys);
      wikiValuesText = ''
        timezone: ${clusterTimeZone}
        bookstack:
          uid: ${toString wikiStorage.bookstackUid}
          gid: ${toString wikiStorage.bookstackGid}
        database:
          uid: ${toString wikiStorage.databaseUid}
          gid: ${toString wikiStorage.databaseGid}
        persistence:
          size: ${wikiStorage.size}
          claimName: ${wikiStorage.claimName}
          storageClass: ${wikiStorage.storageClass}
        secret:
          keys:
        ${lib.concatMapStringsSep "\n" (k: "    - ${k}") wikiSecretKeys}
        oidc:
          issuer: ${inputs.self.lib.issuerUrl}
          egressCidrs:
        ${lib.concatMapStringsSep "\n" (c: "    - ${c}") cfg.wikiOidcEgressCidrs}
      '';

      # ── roborock (local_roborock_server, on roque) ────────────────────
      #
      # The one app whose PV is welded to a node that is NOT the one this
      # module runs on: the pod and its PV select on `storage=roque`, the label
      # the k3s agent config sets when roque joins the cluster (the same
      # stable label scheme the wiki's PV selects on). Until that join lands,
      # the pod stays Pending — which is the correct answer to "the node is
      # not there yet".
      # The one timezone for everything cluster-side: vacuum schedules, cron
      # jobs, container TZ envs all read the host's own `time.timeZone`
      # (nix/system/nix-settings.nix), so there is exactly one place a zone
      # change touches. A null zone would silently schedule by UTC.
      clusterTimeZone = lib.throwIf (config.time.timeZone == null)
        "services.k3s: chart timezone values are read from time.timeZone and this host leaves it null — set it rather than letting workloads schedule by UTC"
        config.time.timeZone;
      roborockStorage = {
        hostPath = "/var/lib/roborock";
        # 984 is unassigned on roque the way 983 is on mjolnir; the server
        # runs as this uid and the host directory is pre-owned by the
        # tmpfiles rule below.
        serverUid = 984;
        serverGid = 984;
        size = "5Gi";
        storageClass = "roborock-data";
        claimName = "roborock-data";
        claimNamespace = "roborock";
        nodeLabel = "roque";
        # The listener ports, interpolated into the config skeleton above and
        # the chart's containerPort/hostPort/NetworkPolicy below: one source,
        # because a hostPort mapped to a container listening on a different
        # port is a pod that starts and serves nothing.
        httpsPort = 555;
        mqttTlsPort = 8881;
        # What the vacuum's world calls the server. Consumed by
        # roborockConfigText below and by nothing else — no chart template
        # reads it, so it lives here and not in values.yaml, where it would
        # be a second thing that can drift.
        stackFqdn = "api-rr.local.struble.app";
        region = "us";
      };
      # The `roborock-config` Secret: what the chart's secret volume mounts
      # (key names hardcoded in the chart, matching --from-file=CONFIG_TOML/
      # =CLOUDFLARE_TOKEN below). The sops values that feed them are
      # roborockSopsKeys; see
      # k8s/apps/roborock/SECRETS.md for why the whole config.toml is one
      # Secret (the app accepts file references only for the Cloudflare
      # token, so the password hashes and session secret must be inline in
      # the assembled file).
      roborockSopsKeys = [
        "admin-password-hash"
        "session-secret"
        "protocol-login-email"
        "protocol-pin-hash"
        "acme-email"
        "cloudflare-token"
      ];
      roborockSopsVar = k: "ROBOROCK_${lib.toUpper (lib.replaceStrings [ "-" ] [ "_" ] k)}";
      roborockSecretReads = lib.concatMapStringsSep "\n"
        (k: ''${roborockSopsVar k}="$(cat ${config.sops.secrets."services/roborock/${k}".path})"'')
        roborockSopsKeys;
      roborockSecretSentinelPairs = lib.concatMapStringsSep " "
        (k: "\"${k}:${"$" + roborockSopsVar k}\"")
        roborockSopsKeys;
      # The config skeleton the apply pass assembles. The `''${ROBOROCK_*}`
      # placeholders are filled by envsubst from sops in the oneshot; a value
      # containing `$` (a pbkdf2 hash is full of them) is inserted verbatim
      # by envsubst, which is why this is envsubst and not sed — sed's
      # replacement text treats `$` and `&` specially.
      roborockConfigText = ''
        [network]
        stack_fqdn = "${roborockStorage.stackFqdn}"
        bind_host = "0.0.0.0"
        https_port = ${toString roborockStorage.httpsPort}
        mqtt_tls_port = ${toString roborockStorage.mqttTlsPort}
        # The host's zone (nix/system/nix-settings.nix), the same single source
        # the forecats nightly's CronJob schedules in — the vacuum's clock and
        # schedules ride it too.
        timezone = "${clusterTimeZone}"
        region = "${roborockStorage.region}"

        [broker]
        # Embedded: the image ships mosquitto, and the broker is a subprocess
        # of the server, not a peer workload.
        mode = "embedded"
        mosquitto_binary = "mosquitto"
        enable_topic_bridge = true

        [storage]
        data_dir = "/data"

        [logging]
        max_size_mb = 10
        backup_count = 3

        [tls]
        mode = "cloudflare_acme"
        # The app issues base_domain + *.<base_domain>. Its own FQDN sits two
        # labels under the apex on purpose (so the public `*.struble.app`
        # wildcard at Cloudflare cannot see it), and a one-level wildcard does
        # not cover a two-level name — base_domain is local.struble.app so
        # the issued wildcard does.
        base_domain = "local.struble.app"
        email = "''${ROBOROCK_ACME_EMAIL}"
        cloudflare_token_file = "/run/secrets/cloudflare-token"
        renew_days_before = 30
        renew_check_seconds = 43200
        acme_server = "zerossl"

        [admin]
        password_hash = "''${ROBOROCK_ADMIN_PASSWORD_HASH}"
        session_secret = "''${ROBOROCK_SESSION_SECRET}"
        session_ttl_seconds = 86400
        protocol_auth_enabled = true
        # false once the vacuum is onboarded (RUNBOOK step 7): a true value
        # lets any client the NetworkPolicy admits pair an additional device
        # to this server. Flip to true only for a deliberate re-onboard, and
        # back after.
        new_connections_enabled = false
        protocol_login_email = "''${ROBOROCK_PROTOCOL_LOGIN_EMAIL}"
        protocol_login_pin_hash = "''${ROBOROCK_PROTOCOL_PIN_HASH}"

        [turn]
        # Disabled for v1: the camera feature is deliberately deferred (it
        # needs its own short hostname, coturn and go2rtc).
        mode = "disabled"
      '';
      roborockValuesText = ''
        namespace: ${roborockStorage.claimNamespace}
        server:
          timezone: ${clusterTimeZone}
          httpsPort: ${toString roborockStorage.httpsPort}
          mqttTlsPort: ${toString roborockStorage.mqttTlsPort}
          uid: ${toString roborockStorage.serverUid}
          gid: ${toString roborockStorage.serverGid}
        persistence:
          size: ${roborockStorage.size}
          claimName: ${roborockStorage.claimName}
          storageClass: ${roborockStorage.storageClass}
        ingress:
          cidrs:
        ${lib.concatMapStringsSep "\n" (c: "    - ${c}") cfg.roborockIngressCidrs}
      '';
      # The skeleton as a file for the oneshot's envsubst to read.
      roborockConfigSkeleton = pkgs.writeText "roborock-config-skeleton.toml" roborockConfigText;
      # The PV is generated rather than checked against the claim: it is
      # pre-bound by claimRef, so a capacity below the claim's request never
      # binds and never errors.
      wikiPvManifest = pkgs.writeText "wiki-local-pv.yaml" ''
        # Generated from `wikiStorage` in nix/services/k3s.nix, which also owns
        # the host subdirectories and the claim this volume binds to.
        #
        # Local, not NFS: a database on NFS is a latency story nobody needs. Not a
        # hostPath volume in the pod, which would break the namespace's Pod
        # Security posture.
        #
        # ONE volume, TWO mounts: the chart mounts it twice with subPath (mysql/
        # for the database, bookstack/ for the app's /config). A database-only
        # volume loses every uploaded image on a pod delete, and loses it quietly,
        # because a node-pinned volume reschedules so rarely that nobody sees it
        # happen.
        apiVersion: v1
        kind: PersistentVolume
        metadata:
          name: ${wikiStorage.claimName}
          labels:
            app.kubernetes.io/part-of: wiki
        spec:
          capacity:
            storage: ${wikiStorage.size}
          accessModes:
            - ReadWriteOnce
          # The only copy of the wiki's content until the backup timer exists: a
          # deleted PVC must not also delete the data.
          persistentVolumeReclaimPolicy: Retain
          storageClassName: ${wikiStorage.storageClass}
          # Pre-bound to the wiki claim: while this PV sat Available, any claim
          # in any namespace asking for this storage class could have won it,
          # and on a single-node cluster the node affinity would never have
          # refused them.
          claimRef:
            namespace: ${wikiStorage.claimNamespace}
            name: ${wikiStorage.claimName}
          local:
            path: ${wikiStorage.hostPath}
          nodeAffinity:
            required:
              nodeSelectorTerms:
                - matchExpressions:
                    # The stable `storage` label, not kubernetes.io/hostname: a
                    # node rename would otherwise orphan the volume.
                    - key: storage
                      operator: In
                      values:
                        - mjolnir
      '';
      roborockPvManifest = pkgs.writeText "roborock-local-pv.yaml" ''
        # Generated from `roborockStorage` in nix/services/k3s.nix, which also
        # owns the host directory (tmpfiles below) and the claim this volume
        # binds to. Local, not NFS: the server writes device snapshots and
        # ACME state continuously, and nothing about the vacuum's data wants a
        # network filesystem. Not a hostPath in the pod: that would break the
        # namespace's Pod Security posture.
        apiVersion: v1
        kind: PersistentVolume
        metadata:
          name: ${roborockStorage.claimName}
          labels:
            app.kubernetes.io/part-of: roborock
        spec:
          capacity:
            storage: ${roborockStorage.size}
          accessModes:
            - ReadWriteOnce
          # The device keys and onboarding state live here: a deleted claim
          # means re-onboarding the vacuum, so the data outlives the claim.
          persistentVolumeReclaimPolicy: Retain
          storageClassName: ${roborockStorage.storageClass}
          # Pre-bound to the roborock claim: while this PV sat Available, any
          # claim in any namespace asking for this storage class could have
          # won it, and a node-affinity-only PV on the wrong node never
          # refuses anything.
          claimRef:
            namespace: ${roborockStorage.claimNamespace}
            name: ${roborockStorage.claimName}
          local:
            path: ${roborockStorage.hostPath}
          nodeAffinity:
            required:
              nodeSelectorTerms:
                - matchExpressions:
                    # The stable `storage` label, not kubernetes.io/hostname:
                    # a node rename would otherwise orphan the volume.
                    - key: storage
                      operator: In
                      values:
                        - ${roborockStorage.nodeLabel}
      '';
      forecatsVolumeNames = builtins.attrNames forecatsStorage.volumes;
      forecatsVolume = name: forecatsStorage.volumes.${name};
      forecatsVolumeClaim = name: "forecats-${name}";
      # The host directory a volume is a bind mount of: who owns it, with what
      # mode, and so whether a given uid can read it. The tmpfiles rule that
      # creates the directory and the values the chart renders are two views of
      # one directory, and a pod whose uid does not reach it mounts the claim
      # without complaint and reads EACCES from every request; nothing about the
      # pod, the claim or the PV records that.
      forecatsVolumeDirectory = name:
        let
          v = forecatsVolume name;
          # Owner and group only for the volume a pod writes; the inputs nothing
          # writes stay world-readable, so any uid the cluster gives a pod can
          # still open them.
          mode = if v.writable then "0770" else "0755";
        in
        {
          inherit mode;
          uid = if v.writable then forecatsStorage.uid else 0;
          gid = if v.writable then forecatsStorage.gid else 0;
          # The mode's "other" digit: what is left for every uid that is neither
          # `uid` nor `gid`. Read off the mode here rather than parsed from it in
          # a template, because a template that reads a mode wrong reaches a
          # conclusion about a permission the host does not set.
          readableByAll = builtins.elem (lib.substring 3 1 mode) [ "4" "5" "6" "7" ];
        };
      # The namespace the PVs' claimRef below and the apply pass's -n both read, so
      # no render can point a volume at a namespace its claim is not in. A value
      # that could never name one fails evaluation instead: it would leave a PV
      # Available forever beside a claim whose only event says no persistent volume
      # found.
      forecatsNamespace =
        lib.throwIfNot
          (
            builtins.stringLength forecatsStorage.namespace <= 63
            && builtins.match "[a-z0-9]([-a-z0-9]*[a-z0-9])?" forecatsStorage.namespace != null
          )
          ''
            forecats: "${forecatsStorage.namespace}" is not a Kubernetes namespace name: a lowercase RFC 1123 label of at most 63 characters. The PVs generated in nix/services/k3s.nix are pre-bound by claimRef to it and the apply pass creates it with -n; a value that cannot name a namespace binds nothing, and the claim sits Pending with an event that names no file.''
          forecatsStorage.namespace;
      # The namespace the ai chart is applied into - the fleet's, and the one the
      # `default` apply pass below passes as -n. The forecats chart needs it to tell
      # a claim which namespace to scan for card-holding models and evict from, and
      # the ai chart needs the claimer's namespace for the Role it binds there; a
      # copy of either name in a chart is a claim that scans a namespace nothing runs
      # in and finds a fleet with no models on it.
      modelNamespace = "default";
      # The ServiceAccount a `swapk8s claim` runs as, in the one place it is named.
      # The forecats chart creates it; the ai chart binds the fleet's namespace to it
      # so the claim may delete a model's Deployment. Two charts agreeing on the name
      # by coincidence is a nightly that 403s at 03:00 on a card it was allowed to
      # name, and its namespace is `forecatsNamespace` above rather than a second
      # copy of it here.
      forecatsClaimerServiceAccount = "forecats-nightly";
      # The ConfigMap the ai chart renders the on-demand models' pod specs into.
      # One name because three mechanisms match on it: the head-end mounts it, the
      # nightly claimer mounts a copy of the same object, and the forecats apply
      # pass below selects it out of the ai render to place it in the claimer's
      # namespace - a ConfigMap volume reads only ConfigMaps of its own namespace,
      # and a wake that finds no Deployment has nowhere else to read the spec it
      # creates one from.
      swapk8sSpecsName = "swapk8s-specs";
      # One list for both files, so a claim can never ask for a mode its pre-bound
      # PV does not offer. The items carry their own indentation: an interpolated
      # value lands after the surrounding string's indentation has been stripped.
      forecatsAccessModes = name: lib.concatMapStringsSep "\n" (m: "    - ${m}") (forecatsVolume name).accessModes;
      # Generated rather than hand-written and checked: each PV is pre-bound by
      # claimRef, so a capacity below its claim's request, a class the claim does
      # not ask for, and a claimRef the claim is not in each bind nothing and
      # error nowhere.
      forecatsPvManifest = pkgs.writeText "forecats-local-pvs.yaml" (
        ''
          # Generated from `forecatsStorage` in nix/services/k3s.nix, which also owns
          # the claims that bind these volumes, the host directories they point at,
          # and the namespace the apply pass creates.
          #
          # Cluster-scoped objects only: k3s' manifest loader supplies no namespace,
          # so a namespaced object in this file would be created in `default` and
          # never bind the volume pre-bound to ${forecatsNamespace}. The claims are
          # applied by the forecats pass, whose -n places them.
        ''
        + lib.concatMapStrings (name: let
          v = forecatsVolume name;
        in ''
          ---
          apiVersion: v1
          kind: PersistentVolume
          metadata:
            name: ${forecatsVolumeClaim name}
            labels:
              app.kubernetes.io/part-of: forecats
          spec:
            capacity:
              storage: ${v.size}
            accessModes:
          ${forecatsAccessModes name}
            # Retain, not Delete: deleting a claim must not delete the data, and
            # for the panels the data is the only copy of itself.
            persistentVolumeReclaimPolicy: Retain
            storageClassName: ${forecatsVolumeClaim name}
            # Pre-bound: while one of these sat Available, any claim in any
            # namespace asking for this storage class could have won it, and on a
            # single-node cluster the node affinity would never have refused them.
            claimRef:
              namespace: ${forecatsNamespace}
              name: ${forecatsVolumeClaim name}
            # A local volume rather than a hostPath volume in the pod: the
            # PodSecurity `restricted` this namespace is labelled with refuses
            # hostPath outright, and a PVC is what it allows instead.
            local:
              path: ${v.hostPath}
            nodeAffinity:
              required:
                nodeSelectorTerms:
                  - matchExpressions:
                      # The stable `storage` label, not kubernetes.io/hostname: a
                      # node rename would otherwise orphan the volume.
                      - key: storage
                        operator: In
                        values:
                          - mjolnir
        '')
        forecatsVolumeNames
      );
      # The claims the volumes above are pre-bound to. They go through the
      # forecats pass rather than the PV file, because that pass supplies the
      # namespace with -n and the PV file has no namespace to supply.
      forecatsClaimManifest = pkgs.writeText "forecats-claims.yaml" (
        ''
          # Generated from `forecatsStorage` in nix/services/k3s.nix, which also
          # generates the volumes these claims are pre-bound to.
          #
          # No object here names a namespace: the apply pass supplies it with -n,
          # and the only namespace a forecats manifest writes is a PV's claimRef.
        ''
        + lib.concatMapStrings (name: let
          v = forecatsVolume name;
        in ''
          ---
          apiVersion: v1
          kind: PersistentVolumeClaim
          metadata:
            name: ${forecatsVolumeClaim name}
            labels:
              app.kubernetes.io/part-of: forecats
          spec:
            accessModes:
          ${forecatsAccessModes name}
            storageClassName: ${forecatsVolumeClaim name}
            resources:
              requests:
                storage: ${v.size}
        '')
        forecatsVolumeNames
      );
      # The Secret the render pod reads. Built from the text above, so the
      # check at the foot of this file asserts on the bytes that reach the
      # cluster.
      forecatsSecretManifest = pkgs.writeText "forecats-secret.yaml" forecatsSecretText;
      # Each read names `config.sops.secrets.<name>` directly, so a key added to
      # `forecatsSecret.keys` without its declaration in the `sops.secrets`
      # block below fails evaluation instead of applying a Secret whose value is
      # empty: the render refuses and the cluster never sees the gap.
      #
      # An empty value is not fatal here, and that is the whole point of the
      # flag. `exit 1` at this line aborted the oneshot before a single apply
      # ran, so one household value decided whether cluster, default,
      # monitoring, gpu, kube-system and wiki deployed. FORECATS_DEPLOY gates
      # the forecats pass instead; the pass is skipped whole, never applied
      # half-built (see the note beside the pass).
      #
      # A secret that is not there to read is the same blast radius: nixpkgs runs
      # every unit `script` under `set -e`, so a bare `cat` of a path sops-nix has
      # not materialised — or has materialised unreadable — aborts the oneshot at
      # the read, which is why each read sits behind `-r`.
      forecatsSecretReads = ''
        FORECATS_DEPLOY=1
        # A gap is named where it is found — the apply chain runs much later and
        # its own skip line carries no reason — and gates the pass below.
        forecats_skip() {
          echo "forecats: error: $1; skipping the forecats pass" >&2
          FORECATS_DEPLOY=0
        }
      '' + lib.concatMapStringsSep "\n" (
        key:
        let
          sopsName = forecatsSopsName key;
          env = forecatsEnvName key;
          secretPath = config.sops.secrets."${sopsName}".path;
          # `ref` is the shell's own reference to the variable the line below
          # reads — `$FORECATS_CALENDAR_FEEDS` — so each test judges the
          # decrypted value and not the literal text of its name. Built by
          # concatenation because neither shorter spelling works: `${env}`
          # interpolates the name and leaves no `$`, and `$${env}` stays the
          # literal `$` `{env}`, which the shell reads as its PID and a brace.
          ref = "$" + env;
        in
        ''
          ${env}=""
          if [ -r ${secretPath} ]; then
            ${env}="$(cat ${secretPath})"
            [ -n "${ref}" ] || forecats_skip "sops secret ${sopsName} is empty"
            [ "${ref}" = "unset" ] && echo "forecats: ${sopsName} is still the 'unset' placeholder; the render pod will refuse the nightly run until nix/services/homelab/homelab-forecats-secrets.yaml holds the real value" >&2 || true
          else
            forecats_skip "sops secret ${sopsName} is not readable at ${secretPath}"
          fi
          export ${env}_B64="$(printf '%s' "${ref}" | $OPENSSL base64 -A)"
        ''
      ) forecatsSecret.keys;
      # The four weight files a render opens are the MiniMax H3 model, licensed to
      # the owner rather than owned, and the grant permits the render only while the
      # owner keeps a mechanism for reporting a suspected violation of the agreement
      # or its acceptable use policy reachable from what they publish. So the weights
      # volume and a report address are one decision: a configuration that declares
      # the volume and clears the address fails here rather than publishing a panel
      # nobody can object to.
      #
      # A blank address is the only failure a build can see. That the address is a
      # real inbox somebody monitors is not assertable from here — the option
      # defaults to a placeholder, and only the owner's config makes it an address.
      forecatsReportAddress = lib.throwIfNot (cfg.forecats.reportAddress != "") ''
        forecats: services.k3s.forecats.reportAddress is blank while the render reads the
        licensed MiniMax H3 weights from ${(forecatsVolume "weights").hostPath}. The grant
        that permits those weights obliges the owner to keep a way to report a suspected
        violation of it reachable from the panel, so name their inbox in config; the
        default is a placeholder, which is not a value to restore by clearing this option.
      '' cfg.forecats.reportAddress;
      # The host facts the forecats chart renders with; its templates `required`
      # them, so a bare `helm template` fails instead of inventing a claim name
      # that binds nothing.
      #
      # The card-claim window is the one number here that this repository writes
      # down somewhere else. The shim requires `--pod-claim-window` because the
      # router's wake deadline is summed from it (head-end-configmap.yaml in the ai
      # chart), and that number is written in the ai chart's values file. A forecats
      # copy of it would be a term of a deadline no render can see move, so the
      # file that owns it is read instead — one key, matched over the whole line and
      # required to appear exactly once, so a rename or a reindent fails the
      # evaluation rather than yielding a window nobody budgeted.
      forecatsPodClaimWindowSeconds =
        let
          aiValues = builtins.unsafeDiscardStringContext (builtins.readFile (k8sDir + "/apps/ai/values.yaml"));
          pattern = "  podClaimWindowSeconds: ([0-9]+)";
          lines = builtins.filter (l: builtins.match pattern l != null) (lib.splitString "\n" aiValues);
          reason = ''
            forecats: the shim's --pod-claim-window is read from headEnd.podClaimWindowSeconds
            in k8s/apps/ai/values.yaml, because the router's wake deadline is summed from
            that same number. ${builtins.toString (builtins.length lines)} lines in that file
            matched the whole-line pattern, and one is required: a second copy of the
            window in the forecats chart would be a deadline term no render can see.'';
        in
        lib.throwIfNot (builtins.length lines == 1) reason (builtins.fromJSON (builtins.head (builtins.match pattern (builtins.head lines))));
      # The research model the nightly's claim wakes, checked against the ai
      # chart's on-demand set. The wake reads the model's spec from the specs
      # ConfigMap the ai chart renders, so a name outside that set is a wake that
      # fails every night and a panel drawn without the line - checked here
      # rather than trusted to two comment blocks that say so.
      forecatsResearchModel =
        let
          aiValues = k8sDir + "/apps/ai/values";
          # One entry per file under models:; the entry's key is the model name
          # the chart merges on, and lifecycle: on-demand is what lets the
          # claimer wake it.
          onDemand = lib.filter (name:
            builtins.match ".*lifecycle: on-demand.*" (builtins.unsafeDiscardStringContext
              (builtins.readFile (aiValues + "/${name}.yaml"))) != null) [
            "flash-next-strata-iq4xs-2gpu"
            "flash-next-strata-iq4xs"
            "gemma-4-26b-a4b-think"
            "gemma-4-26b-a4b"
            "qwen3-6-35b-iq4xs"
            "swift-qwen3-8-27b"
          ];
          # One whole line, counted the way the pod-claim window is: a line list
          # matching the pattern, exactly one required.
          statedLines = builtins.filter (l: builtins.match "  researchModel: [A-Za-z0-9._/-]+" l != null)
            (lib.splitString "\n" (builtins.unsafeDiscardStringContext
              (builtins.readFile (k8sDir + "/apps/forecats/values.yaml"))));
          stated = if statedLines == [ ] then null
            else builtins.head (builtins.match "  researchModel: ([A-Za-z0-9._/-]+)" (builtins.head statedLines));
        in
        lib.throwIfNot (builtins.length statedLines == 1)
          "forecats: ${builtins.toString (builtins.length statedLines)} lines in k8s/apps/forecats/values.yaml matched '  researchModel: <name>', and exactly one is required: the claim's wake is checked against the ai chart's on-demand set through this line, and a second copy would be a value no render can see move."
          (lib.throwIfNot (builtins.elem stated onDemand)
            "forecats: nightly.researchModel is ${stated}, which no model in k8s/apps/ai/values/ declares lifecycle: on-demand. The wake reads that model's spec from the specs ConfigMap the ai chart renders, so a name the set does not carry is a wake that fails every night and a panel drawn without the line. Name an on-demand model, or declare this one on-demand.")
          stated;

      # The zone the nightly's CronJob is scheduled in. `time.timeZone` is nullable
      # and null means "UTC, set imperatively"; a nightly scheduled in a zone nobody
      # named is exactly what the explicit `spec.timeZone` exists to prevent, so the
      # evaluation refuses rather than rendering "UTC" into the manifest.
      forecatsScheduleTimeZone = lib.throwIf (config.time.timeZone == null)
        ''forecats: the nightly CronJob's spec.timeZone is read from time.timeZone and this host leaves it null, which means UTC and a schedule read in a zone nobody chose. Set time.timeZone (nix/system/nix-settings.nix sets it for every host) rather than letting the nightly be scheduled by the control plane's clock.''
        config.time.timeZone;
      # The names the publish step writes its artefacts under, read out of the file
      # the publish step reads them from. The viewer serves that list and the page
      # fetches out of it, so the two ends of the request cannot be moved apart by a
      # change to one of them: renaming a published artefact in Python renames the
      # path the chart renders, and a chart that wanted a name the file does not
      # carry fails its own `required`. Read as JSON rather than matched out of the
      # Python source, because the file is the data and the module that imports it
      # is not.
      forecatsPublishedArtefacts = builtins.fromJSON (builtins.readFile
        ../../src/forecats-pipeline/forecats_pipeline/published-artefacts.json);
      # The render pod's deadline, read out of the file the pipeline adds its own
      # stage constants up into. Every term of that sum is a Python constant (the
      # sampler schedule, the rendition list, the occasion cap, the model-call
      # timeout), so a figure written beside the chart value moves with nothing
      # going red; `render_budget.py` states once which layer refuses what, and
      # what a kill instead of a refusal costs. What this evaluation cannot see is
      # that the file is current: the suite asserts it (`test_render_budget.py`),
      # and a render that clears the number never claims the budget is generous.
      forecatsRenderPodBudgetSeconds = toString (builtins.fromJSON (builtins.readFile
        ../../src/forecats-pipeline/forecats_pipeline/render-budget.json)).render_pod_budget_seconds;
      forecatsValuesText = ''
        # The namespace the apply pass creates and applies into. A template that
        # names a namespace inside a string it emits reads this: the render runs
        # with no --namespace, so .Release.Namespace would answer "default".
        namespace: ${forecatsNamespace}
        # The ids every pod in this chart runs as. They are the owner of the
        # writable volume's host directory, because that directory is 0770 and a
        # pod that is neither its owner nor its group is left with the mode's last
        # digit, which is none. The chart renders them into all three pods and
        # tests them against each volume's owner, so a uid that reaches nothing
        # fails the render instead of reading EACCES at 03:20.
        pod:
          uid: ${toString forecatsStorage.uid}
          gid: ${toString forecatsStorage.gid}
        # The zone the nightly's schedule is evaluated in. A CronJob with no
        # spec.timeZone is scheduled in the control plane's own zone, which is a fact
        # about where the server happens to be; this is the value that decides when
        # 03:00 is. It is the host's own `time.timeZone` — the zone the node's clock
        # runs on, and the zone the Secret's `place-timezone` names — because a
        # hand-written copy in the chart is a schedule that drifts from the host it
        # runs on, and the Secret cannot be read at render time (sops materialises it
        # on the node, and the schedule is evaluated by kube-controller-manager).
        nightly:
          timeZone: "${forecatsScheduleTimeZone}"
          render:
            # The floor the pipeline publishes for one nightly: the sum its stages
            # price, read from render-budget.json beside the artefact names.
            budgetSeconds: ${forecatsRenderPodBudgetSeconds}
            # The render pod's bound, set to that floor. templates/_helpers.tpl
            # refuses a render whose bound is under the floor and names both, so a
            # split is caught at render time and not as a pod killed mid-rendition
            # at 03:20. Nothing nix emits reaches that refusal: this -f is the last
            # one the render merges, so the key comes from a values file only when a
            # hand-written -f is passed after it.
            activeDeadlineSeconds: ${forecatsRenderPodBudgetSeconds}
          # The model the nightly's claim wakes, asserted by forecatsResearchModel
          # against the ai chart's on-demand set at evaluation: a name the set
          # does not carry fails the deploy, not the wake at 03:00.
          researchModel: ${forecatsResearchModel}
        render:
          # The nightly's own command, as a store path the store volume mounts
          # read-only. The font the overlay stage opens is fixed inside this
          # package's wrapper, so nothing below names a font.
          pipeline: ${builtins.unsafeDiscardStringContext cfg.forecats.pipelinePackage}
          # Empty means the host has not named a CUDA diffusion CLI; the render
          # then resolves `sd-cli` from PATH, which inside a pod is a container
          # PATH and never has it — so a host that wants to render names the
          # binary here. The context is discarded for the same reason as the
          # bundles above: keeping it makes the chart render derive from the
          # CUDA build, which the macOS deploy machine cannot run, and the path
          # stays in the deploy closure through system.extraDependencies.
          sdCliBinary: "${builtins.unsafeDiscardStringContext cfg.forecats.sdCliBinary}"
          # Empty keeps the model definition's preset, which routes the photos to
          # the DiT as VAE latents — the only channel by which the denoiser sees
          # either cat's coat, and the two brothers differ in coat alone. The
          # alternative (pass_to_dit=false, vision conditioner only) was measured
          # on 2026-12-17: it drew Milo's white markings on Mochi.
          refImageArgs: ""
        gpu:
          pool: "${cfg.forecats.gpuPool}"
        # The release whose Prometheus CR selects the rules this chart ships.
        # kube-state-metrics is scraped by the ServiceMonitor that release
        # installs, and the same release's Prometheus loads only the rules
        # labelled with it — so this is the wiring that turns a rule file into an
        # alert, and the chart `required`s it rather than hardcoding a release
        # name that lives here.
        prometheus:
          ruleReleaseLabel: "${kpsRelease}"
        # What a claim is made of, as store paths the store volume mounts
        # read-only: the shim that chooses the card, the API client that
        # creates the pod carrying it, and the substitution that puts the chosen
        # card into that pod's spec. Each is already in this system's closure for a
        # reason of its own — `system.build.swapHeadEnd` is a toplevel build product,
        # and the activation script below runs both `k3s kubectl` and `envsubst` —
        # so the discarded string contexts cost nothing, and the pod runs the build
        # the host runs instead of a tag someone moved.
        tools:
          swapHeadEnd: ${builtins.unsafeDiscardStringContext cfg.aiChart.headEndBundle}
          kubectl: ${builtins.unsafeDiscardStringContext pkgs.kubectl}
          envsubst: ${builtins.unsafeDiscardStringContext pkgs.envsubst}
          # k3s is deliberately absent from this list. `k3s kubectl` inside a pod
          # finds no /etc/rancher/k3s/k3s.yaml (the host's own file is not mounted)
          # and no KUBECONFIG, and k3s responds to a missing config by bootstrapping
          # its data dir in /tmp and unpacking its embedded binaries, which OOMs the
          # 128Mi claimer before the kubectl help text renders. kubectl from nixpkgs
          # reads the in-cluster ServiceAccount config natively, which is the only
          # config a pod has.
          # The zone database, and not a binary. The claimer's base is
          # python:3.12-alpine; musl resolves a `TZ` name only against
          # `/usr/share/zoneinfo` and answers a name it cannot find with UTC and no
          # error — at the scheduled 03:00 local of a place ahead of UTC that is
          # yesterday, and yesterday's published panel is a dedup hit that exits 0
          # and leaves the day undrawn. The chart mounts this path's
          # `share/zoneinfo` where musl looks, through the same store volume the
          # binaries above are read through, so the pod installs no package and opens
          # no connection; an `apk add tzdata` at the top of the loop is the
          # alternative, and it makes knowing what day it is a network dependency.
          # `system.extraDependencies` in nix/hosts/mjolnir/default.nix is what puts
          # this path in the deploy's closure — being reachable through the store
          # volume is not that.
          tzdata: ${builtins.unsafeDiscardStringContext pkgs.tzdata}
        claim:
          podClaimWindowSeconds: ${toString forecatsPodClaimWindowSeconds}
          serviceAccount: ${forecatsClaimerServiceAccount}
        # The namespace the model fleet runs in. A claim scans card-owning pods in
        # both namespaces and in neither on its own: the render's pod is in this
        # chart's, the models it may take a card from are there, and a scan of one
        # of the two answers "free" for a card the other already holds.
        fleet:
          namespace: ${modelNamespace}
          # The ConfigMap of the fleet's pod specs, applied into this namespace by
          # the forecats pass below (a ConfigMap volume cannot reach across a
          # namespace boundary) so the claim's own wake can create the model it is
          # warming from the spec the ai chart rendered.
          specsConfigMap: ${swapk8sSpecsName}
        persistence:
          volumes:
        ${lib.concatMapStrings (name: let
          v = forecatsVolume name;
          d = forecatsVolumeDirectory name;
        in
          "    - name: ${name}\n"
          + "      claimName: ${forecatsVolumeClaim name}\n"
          + "      storageClass: ${forecatsVolumeClaim name}\n"
          + "      size: ${v.size}\n"
          + "      mountPath: ${v.hostPath}\n"
          + "      readOnly: ${lib.boolToString (!v.writable)}\n"
          # The ownership of the host directory this volume is a bind mount of,
          # and the mode it is created with by the tmpfiles rule above. The chart
          # reads them to refuse a pod whose uid cannot reach the volume, which is
          # the one thing a bind mount cannot report on its own.
          + "      ownerUid: ${toString d.uid}\n"
          + "      ownerGid: ${toString d.gid}\n"
          + "      mode: \"${d.mode}\"\n"
          + "      readableByAll: ${lib.boolToString d.readableByAll}\n")
        forecatsVolumeNames}
        # The Secret the calendar address and the place arrive in. The chart reads
        # `name` and hands the pod every key through `envFrom`, which is why the key
        # names are the contract: `keys` itself is read by the check at the foot of
        # this file, not by a template, because a Secret key nothing names is a
        # value the deploy decrypts for nobody.
        secret:
          name: ${forecatsSecret.name}
          keys:
        ${lib.concatMapStringsSep "\n" (key: "    - ${forecatsEnvName key}") forecatsSecret.keys}
        # The published names, as JSON — which is YAML, on one line, with no second
        # copy of a name for a change to one of them to forget. This is the viewer's
        # whole whitelist and the page's whole vocabulary of fetches; the chart
        # `required`s it and refuses the shapes a published name must not have
        # (templates/_helpers.tpl), including the private ones it must not serve.
        viewer:
          published: ${builtins.toJSON forecatsPublishedArtefacts}
        # Where a viewer reports a panel they believe breaks the MiniMax H3 grant or
        # its acceptable use policy. The pipeline emits the same value into every
        # panel's provenance sidecar, so the address reaches anyone who can see the
        # picture; a chart that shows the panel renders it beside that picture and
        # `required`s it, and hands it to the render as FORECATS_REPORT_ADDRESS, so
        # the obligation cannot be dropped by a chart edit.
        report:
          address: "${forecatsReportAddress}"
      '';
      # A directory under k8s/apps/ is an app chart when it carries a Chart.yaml.
      # `just k8s-render` and the CI preview render apply the same rule, so an
      # app cannot be discovered by one of the three and missed by another.
      # NOTE (2026-09-24): we deliberately do NOT use
      # services.k3s.autoDeployCharts — it only takes a remote-repo URL or a
      # pre-packaged .tgz with a SINGLE values source, and can't do a local
      # unpacked chart + several merged -f values files + .Files.Get. Use
      # autoDeployCharts for future remote-repo charts only.
      appCharts = builtins.filter (
        name: builtins.pathExists (k8sDir + "/apps/${name}/Chart.yaml")
      ) (builtins.attrNames (builtins.readDir (k8sDir + "/apps")));

      # The values a build supplies rather than the chart: a store path or a host
      # fact that must enter the render so the generation retains it, and so the
      # host and the manifest cannot disagree. Held as text so a preview can eval
      # it without building; a chart absent from this list renders with no extras,
      # and the charts that need one `required` those values, so forgetting an
      # entry fails the render instead of passing quietly.
      # The values a build supplies rather than the chart, as text.
      #
      # `unsafeDiscardStringContext` on the two bundle paths is what lets
      # `nix eval .#...appChartValues.ai` work at all: a string carrying a store
      # path's context makes nix realise that derivation, and the swap head-end is
      # a dynamic derivation, so the eval dies on `dynamic-derivations is
      # disabled`. Dropping the context would otherwise cost retention — the
      # bundles would not be dependencies of anything the deploy ships — except
      # that `system.extraDependencies` in nix/hosts/mjolnir/default.nix puts
      # `system.build.strata` and `system.build.swapHeadEnd` into the toplevel
      # closure directly, which is the one mechanism deploy-rs honours: it builds
      # and copies what the toplevel needs, mention is not enough.
      chartBuildValuesText = {
        # The strata bundle is BUILT here, not pinned in a values file: this is
        # what links config.system.build.strata into the pod. See
        # strataBundleValuesText above for why that link is the whole design.
        ai = strataBundleValuesText + headEndValuesText;
        wiki = wikiValuesText;
        roborock = roborockValuesText;
        forecats = forecatsValuesText;
      };

      chartBuildValues = lib.mapAttrs (
        name: text: pkgs.writeText "${name}-build-values.yaml" text
      ) chartBuildValuesText;

      renderAppChart =
        name:
        pkgs.runCommand "${name}-chart-rendered"
          {
            src = k8sDir;
            nativeBuildInputs = [ pkgs.kubernetes-helm ];
          }
          ''
            mkdir -p $out
            # one -f per values file (a bare glob expands to positional chart args).
            # The -f test is not paranoia: a chart with no values/ directory leaves
            # the glob literal, and helm then fails on the file it cannot open.
            F=(-f $src/apps/${name}/values.yaml)
            for f in $src/apps/${name}/values/*.yaml; do
              if [ -f "$f" ]; then F+=(-f "$f"); fi
            done
            ${lib.optionalString (chartBuildValues ? "${name}") ''F+=(-f ${chartBuildValues.${name}})''}
            helm template ${name} $src/apps/${name} "''${F[@]}" > $out/rendered.yaml
          '';

      appChartRenders = lib.genAttrs appCharts renderAppChart;

      # curl for the oneshot below (the metrics-key registration talks to the
      # gateway's /metrics + /key/generate over HTTP). Wrapped in a
      # single-output script because interpolating curl's default `bin`
      # output directly into the oneshot's script string produces a named-output
      # string-context element that `nix eval --raw/--write-to` on the script
      # attribute chokes on (Bad String Context element); the wrapper's `out`
      # output keeps the oneshot's context uniformly `!out!`. Runs on the
      # target (remoteBuild), like the render derivations above.
      scrapeCurl = pkgs.writeShellScript "scrape-curl" ''
        exec ${pkgs.curl}/bin/curl "$@"
      '';

      # ── Monitoring (Grafana/Prometheus/Loki/Alloy/DCGM) ──────────────
      # All monitoring charts use the render-then-apply pattern (render with
      # `helm template` at build time, `kubectl apply` in the activation script):
      #   - loki/alloy/dcgm: static values → rendered at build time.
      #   - kps: its alertmanager telegram creds + grafana admin password come
      #     from sops, which sops-nix only materialises at RUNTIME (/run/secrets/),
      #     so kps is rendered in the activation script (where the secrets exist).
      # We deliberately do NOT use services.k3s.autoDeployCharts: with
      # `values = <path>` it runs `yq` (fromYaml) at EVALUATION time, which forces
      # a build of an x86_64-linux derivation and breaks cross-arch deploys from
      # the Mac (nix flake check runs on aarch64-darwin). Render-then-apply keeps
      # the render a build-time derivation (built on the target), so eval stays
      # arch-independent. Charts are fetched with fetchurl (allowed in sandboxed
      # builds, unlike a `helm pull` runCommand the sandbox's network block
      # rejects), hash-pinned to the GitHub release .tgz.
      kpsChart = pkgs.fetchurl {
        url = "https://github.com/prometheus-community/helm-charts/releases/download/kube-prometheus-stack-91.7.0/kube-prometheus-stack-91.7.0.tgz";
        sha256 = "989701d6d289a8303b2357e9fcd40522f82932e36ae0d960ed9f9271e167a5bb"; # pragma: allowlist secret
      };

      # The helm release name kube-prometheus-stack is installed as. It is not
      # only a name: the Prometheus CR the chart renders defaults to
      # `spec.ruleSelector: matchLabels: release: <this>`, which decides which
      # PrometheusRules in the cluster are read at all. The app charts that ship
      # their own rules are handed it as `prometheus.ruleReleaseLabel` (see
      # forecatsValuesText) and `required` there, because a rule the operator does
      # not select is a rule that can never fire while looking like coverage.
      kpsRelease = "kps";

      lokiChart = pkgs.fetchurl {
        url = "https://github.com/grafana-community/helm-charts/releases/download/loki-18.13.5/loki-18.13.5.tgz";
        sha256 = "b26289fadb0eab4335e14fc725df92dfa2cc1d8e94e06a76861cf58a7a1d051a"; # pragma: allowlist secret
      };
      alloyChart = pkgs.fetchurl {
        url = "https://github.com/grafana/helm-charts/releases/download/alloy-1.13.0/alloy-1.13.0.tgz";
        sha256 = "bfdda6cb770c3526444897b9cb5a4fb33711c608d364d9e7857ec699a2fff4fb"; # pragma: allowlist secret
      };

      # DCGM exporter: the chart is BUNDLED in the NVIDIA repo (not a remote
      # helm repo), so fetch the source at the pinned tag and render it — same
      # render-then-apply pattern as the ai chart (see the appCharts note).
      dcgmChartSrc = pkgs.fetchFromGitHub {
        owner = "NVIDIA";
        repo = "dcgm-exporter";
        rev = "4.8.4";
        # fetchFromGitHub hashes the UNPACKED dir (not the tarball).
        sha256 = "c7239684e46a7547969c45c39532ec02e5843dbdeaf7e8a818939bc32b091419"; # pragma: allowlist secret
      };
      # dcgm/loki/alloy: static values, rendered at build time (helm template
      # accepts the pre-fetched .tgz chart directly).
      # release: the helm release name (charts embed it in resource names,
      # so it must stay what the cluster already runs).
      monitoringCharts = {
        # dcgm runs in the dedicated gpu/ namespace (PSS privileged: it needs
        # root + SYS_ADMIN for the CDI GPU driver); loki/alloy stay in
        # monitoring/ (PSS baseline is enough — alloy's hostPath /var/log/pods
        # is allowed at baseline).
        dcgm = {
          release = "dcgm-exporter";
          chart = "${dcgmChartSrc}/deployment";
          values = "${k8sDir}/apps/monitoring/values/dcgm-exporter.yaml";
          namespace = "gpu";
        };
        loki = {
          release = "loki";
          chart = lokiChart;
          values = "${k8sDir}/apps/monitoring/values/loki.yaml";
          namespace = "monitoring";
        };
        alloy = {
          release = "alloy";
          chart = alloyChart;
          values = "${k8sDir}/apps/monitoring/values/alloy.yaml";
          namespace = "monitoring";
        };
      };
      monitoringChartRendered = lib.mapAttrs (
        name:
        {
          release,
          chart,
          values,
          namespace,
        }:
        pkgs.runCommand "${name}-chart-rendered"
          {
            nativeBuildInputs = [ pkgs.kubernetes-helm ];
          }
          ''
            mkdir -p $out
            helm template ${release} ${chart} \
              -f ${values} \
              --namespace ${namespace} > $out/rendered.yaml
          ''
      ) monitoringCharts;

      # ── cert-manager (ACME certificate issuance) ──────────────────────
      # Let's Encrypt is the ACME server a later ClusterIssuer will name;
      # nothing here configures one.
      #
      # Vendored as the upstream release manifest, not a chart tarball, because
      # that is all cert-manager publishes on GitHub: the v1.22.0 release's only
      # assets are cert-manager.yaml and cert-manager.crds.yaml. Its chart repo
      # (charts.cert-manager.org) is a URL shape every pin mechanism here is
      # blind to - chart-hashes.sh's pins() and renovate-config-check's CHART
      # pattern match GitHub release URLs, and the vendored-chart custom
      # manager resolves through github-releases - so a pin there would be a
      # hash no check recomputes and a version no update proposes. The release
      # manifest is also the artifact upstream validates for `kubectl apply`
      # itself, so there is no helm render of our own that could drift from it.
      #
      # cert-manager.crds.yaml is deliberately not pinned as well: its six CRDs
      # are the same six this manifest carries inline, and a second pin of one
      # version is one dependency to Renovate but two pins to the tree-side
      # count renovate-config-check compares them against.
      #
      # CRD-first apply: the activation pass splits the CustomResourceDefinition
      # documents out and applies them server-side before the controller, the
      # same treatment as the kps CRDs, because the clusterissuer, issuer and
      # challenge CRDs' openAPIV3Schema overflows the 262144-byte
      # last-applied-configuration annotation.
      certManagerManifest = pkgs.fetchurl {
        url = "https://github.com/cert-manager/cert-manager/releases/download/v1.22.0/cert-manager.yaml";
        sha256 = "31988d40b809e2a07393c3fbcb954601bc262fb50e2c6bfb394f8acf57a348fd"; # pragma: allowlist secret
      };

      # The four container images the release manifest names. The sha256 on
      # the fetchurl above pins the YAML bytes and says nothing about the
      # images the YAML names; a tag is a name a registry can move, and the
      # ClusterRoles in the same manifest hold secrets get/list/watch/create/
      # update/delete at cluster scope, so a tag re-pushed or moved under us
      # lands new code with every Secret in the cluster readable and
      # deletable. Each digest is the index digest scripts/resolve-digest.sh
      # resolves for its tag — what the runtime pulls; a per-architecture
      # digest pulls on one node only — resolved by hand and committed here,
      # because AGENTS.md forbids a CI workflow from querying a live registry
      # and a build that resolved at deploy time would make the deploy depend
      # on the registry being up. The pins live in this module and not in a
      # values file because the manifest is fetched YAML with no values file
      # to carry them; chart-image-digests.yml discovers values files only,
      # and pointing it at this file would have it scan for a pattern this
      # change never introduces.
      certManagerImagePins = {
        cainjector = {
          ref = "quay.io/jetstack/cert-manager-cainjector:v1.22.0";
          digest = "sha256:bdadc8b553f396f148ad62586b573f8faf47a1e4fc4891114374e1ac387aa7ca";
        };
        controller = {
          ref = "quay.io/jetstack/cert-manager-controller:v1.22.0";
          digest = "sha256:cf1702d844d598bb53e8a4dd4effe4f841b3794859283f82fb8f450dd0e46802";
        };
        webhook = {
          ref = "quay.io/jetstack/cert-manager-webhook:v1.22.0";
          digest = "sha256:22153db422d5069ee492b77d62891e4b8b9ab9dd11f18eaee0ff24d4af89ee5b";
        };
        acmesolver = {
          ref = "quay.io/jetstack/cert-manager-acmesolver:v1.22.0";
          digest = "sha256:e2ee200a9dbff9adc03965c64177513412deae42f7a5b838f75567b58c5b9cbb";
        };
      };

      # The manifest the activation script splits and applies, with those four
      # references rewritten to repository:tag@digest. The substitution is
      # literal text over the fetched bytes — yq parses the YAML downstream,
      # nothing here parses it — and both guards fail the build, not the
      # apply: a reference the manifest no longer names means upstream moved
      # an image, and a tag-only reference left after the rewrite means one
      # the list above does not carry.
      certManagerManifestPinned = pkgs.runCommand "cert-manager-pinned.yaml" { } (
        ''
          cp ${certManagerManifest} $out
        ''
        + lib.concatStringsSep "\n" (
          lib.attrValues (lib.mapAttrs (name: pin:
            let
              # sed BRE reads a bare dot as any character; the escaping makes
              # the substitution match the literal reference.
              escaped = lib.replaceStrings [ "." ] [ "\\." ] pin.ref;
            in
            ''
              grep -qF "${pin.ref}" "$out" || {
                echo "error: the cert-manager ${name} image ${pin.ref} is not named by the release manifest; upstream renamed it, and a rewrite that matched nothing would apply the tag-only reference" >&2
                exit 1
              }
              sed -i "s|${escaped}|${pin.ref}@${pin.digest}|g" "$out"
            ''
          ) certManagerImagePins)
        )
        + ''
          # Coverage: every jetstack tag reference left in the file carries a
          # digest — one the rewrite did not touch (an image upstream added, or
          # renamed into a shape the list above does not carry) stays tag-only
          # and fails here. The zero-count guard is the vacuity check
          # chart-image-digests.yml makes of its own file list: a pattern that
          # matches nothing must not pass as "nothing to fix".
          total=$(grep -ohE 'quay\.io/jetstack/[a-zA-Z0-9._-]+:[a-zA-Z0-9._-]+' "$out" | wc -l)
          pinned=$(grep -ohE 'quay\.io/jetstack/[a-zA-Z0-9._-]+:[a-zA-Z0-9._-]+@sha256:[a-f0-9]{64}' "$out" | wc -l)
          [ "$total" -ge 1 ] || {
            echo "error: the coverage check found no jetstack image references at all" >&2
            exit 1
          }
          if [ "$total" != "$pinned" ]; then
            echo "error: $total jetstack image references in the pinned manifest but only $pinned carry a digest" >&2
            exit 1
          fi
        ''
      );
    in
    {
      options.services.k3s.appChartValues = lib.mkOption {
        type = lib.types.attrsOf lib.types.str;
        default = { };
        internal = true;
        description = ''
          Per app chart, the values YAML this build supplies rather than the
          chart: store paths and host facts the render has to own. Set by this
          module. `just k8s-render` and the CI preview eval it and apply the same
          text, so a preview cannot render something other than what the deploy
          applies, and neither has to build anything to get it:
          `nix eval .#nixosConfigurations.<host>.config.services.k3s.appChartValues.<chart>`.
        '';
      };

      options.services.k3s.wikiOidcEgressCidrs = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = [ ];
        description = ''
          IPv4 /32 host routes the BookStack pod may reach on TCP/443: the OIDC
          issuer's address, which the pod resolves through public DNS and so
          leaves the cluster for the edge. k3s' kube-router policy controller has
          no FQDN or L7 rules, so a hostname cannot be expressed at all.

          An empty list is a wildcard, not a refusal - a NetworkPolicy egress rule
          with no peer matches every destination - so the chart fails the render on
          empty, and templates/networkpolicy.yaml refuses anything wider than a /32.
          The address belongs to a VPS, so it can go stale with no commit here; the
          wiki chart's wiki-oidc-egress CronJob re-tests the whole path from inside
          the namespace and alerts on failure.
        '';
      };

      options.services.k3s.roborockIngressCidrs = lib.mkOption {
        type = lib.types.listOf lib.types.str;
        default = [ ];
        description = ''
          IPv4 CIDRs allowed to reach the roborock server's hostPorts (555
          HTTPS, 8881 MQTT/TLS) through the NetworkPolicy: the main LAN, plus
          the vacuum's deadzone VLAN and the HA zone before onboarding. The
          UniFi firewall policies (k8s/apps/roborock/RUNBOOK.md) govern
          the same boundary from outside the cluster — a client one list
          blocks the other must too, so grow both together.

          The chart fails the render on an empty list: an empty ingress list
          is not "no restriction", it is a server no LAN client can reach.
        '';
      };

      options.services.k3s.aiChart = {
        strataBundle = lib.mkOption {
          type = lib.types.str;
          default = "";
          example = "/nix/store/xxxx-strata-0.1.40.3";
          description = ''
            Store path of the Strata engine bundle to render into the ai chart's
            strata model pods. Set it to config.system.build.strata on a host
            that builds one; the render then references the bundle, which is what
            keeps it out of the garbage collector's reach. Left empty, any
            enabled engine: strata model fails to render rather than mounting an
            empty path.
          '';
        };
        strataQ4Bundle = lib.mkOption {
          type = lib.types.str;
          default = "";
          example = "/nix/store/xxxx-strata-q4-0.2.29";
          description = ''
            Store path of the Strata q4_lite bundle (engine + v0.2.29 serve
            stack) for engine: strata-q4lite model pods - the same contract as
            strataBundle, fed by config.system.build.strataQ4.
          '';
        };
        headEndBundle = lib.mkOption {
          type = lib.types.str;
          default = "";
          example = "/nix/store/xxxx-swap-head-end-0.1.0";
          description = ''
            Store path of the swap head-end bundle (llama-swap plus the swapk8s
            shim) that on-demand model pods are driven by. Set it to
            config.system.build.swapHeadEnd on a host that builds one; the bundle
            then reaches the pod through the render instead of through a path
            transcribed into a values file, which is the same rule the strata
            bundle follows and for the same reason. Left empty, no head-end is
            rendered and every model keeps the static lifecycle it has today.
          '';
        };
      };

      # The reporting half of the MiniMax H3 grant, and the only part of it this
      # repository can hold: the grant obliges the owner to keep a mechanism for
      # reporting a suspected violation of the agreement or its acceptable use
      # policy, and to act promptly on notice. Proportionate for a household display
      # is a named address a viewer can find, not a ticket queue.
      #
      # The default is a placeholder and it is deliberately not an empty string: a
      # blank renders as an address that exists and reaches nobody, and the pipeline
      # refuses a publish on it — `_report_address` in forecats_pipeline.pipeline
      # reads this value as FORECATS_REPORT_ADDRESS.
      #
      # The real inbox is personal data and this repository is public, so it belongs
      # in config that is not pushed here and in no file of this tree.
      options.services.k3s.forecats.reportAddress = lib.mkOption {
        type = lib.types.str;
        default = "report@forecats.invalid";
        apply = lib.trim;
        description = ''
          Inbox a viewer of a forecats panel writes to about a picture they believe
          violates the MiniMax H3 grant or its acceptable use policy. Set it to the
          owner's real address in config outside this repository; the `.invalid`
          domain is reserved by RFC 2606, so the placeholder cannot quietly become a
          mailbox someone else reads.
        '';
      };

      # The card pool a nightly render may claim, in the shim's spelling: "0", "1"
      # or "0,1". It is a host fact because it is about the cards bolted into this
      # machine and what else is allowed to wake onto them; the chart renders it as
      # `--gpu-pool` and refuses an empty one, which is the same refusal the shim
      # makes — "a job that will not say which cards it may run on is a job that
      # takes the model's card".
      options.services.k3s.forecats.gpuPool = lib.mkOption {
        type = lib.types.str;
        default = "0,1";
        description = ''
          Comma-separated GPU card numbers the forecats nightly may claim.
        '';
      };

      # The pipeline reaches the pod as a store path the way the strata and
      # swap-head-end bundles do, and for the same reason: the binary the render
      # starts has to be the one this generation built, and a wrapper that resolved
      # a font, a Python or a source tree out of the host would work until the host
      # changed. `nix/forecats-pipeline.nix` fixes the panel font into the wrapper
      # as a store path, so the chart naming this path is the whole of how the
      # overlay stage finds a font.
      options.services.k3s.forecats.pipelinePackage = lib.mkOption {
        type = lib.types.package;
        default = inputs.self.packages.${pkgs.stdenv.hostPlatform.system}.forecats-pipeline;
        defaultText = lib.literalExpression "inputs.self.packages.<system>.forecats-pipeline";
        description = ''
          The forecats nightly pipeline package, whose `bin/forecats-pipeline` the
          render pod runs through the read-only store volume and whose
          `bin/forecats-stage-inputs` the runbook uses on the host. It is installed
          into the system so the store path the pod mounts is one the generation
          retains; the chart render names it without a string context, so
          evaluating the chart values does not build it.
        '';
      };

      # The one render input this repository cannot name: the only nixpkgs build of
      # the diffusion CLI that renders on a card does not evaluate on every host
      # this configuration is built for, and the build that does is the portable
      # one, which exits 0 on a CPU. So the host names it or leaves it to PATH, and
      # an empty value here is that decision recorded rather than a gap.
      options.services.k3s.forecats.sdCliBinary = lib.mkOption {
        type = lib.types.str;
        default = "";
        description = ''
          Store path of the CUDA diffusion CLI the nightly renders with, named by
          the host that holds one. Left empty, the render resolves `sd-cli` from
          PATH and the renderer refuses a build that reports a stub CUDA driver.
        '';
      };

      config = lib.mkIf cfg.enable {
        # The nightly's command is mounted into the render pod from /nix/store, and
        # a store path a pod mounts is only there as long as something retains it.
        # Installing the package is that something, and it is wanted on its own
        # account anyway: `forecats-stage-inputs`, the other half of the same
        # package, is the runbook step that places the weights and the reference
        # photos, and it runs on this host by hand.
        # The environment.systemPackages, sops, chart-render, oneshot and
        # firewall definitions below are guarded on role == "server" where
        # inline: this module is imported by the agent host (roque) too, and
        # the wiki/forecats sops files are deliberately not decryptable
        # there — an unguarded declaration would fail roque's whole
        # activation, not just the parts that never run on it.
        environment.systemPackages =
          lib.mkIf (cfg.role == "server") [ cfg.forecats.pipelinePackage ];

        # One assignment, two layers: the roborock rule applies on every k3s
        # host (the PV binds on roque, storage=roque; the rule is harmless on
        # mjolnir and keeps the shared module as the directory's owner), the
        # rest only on the server.
        systemd.tmpfiles.rules = lib.mkMerge [
          [
            "d ${roborockStorage.hostPath} 0770 ${toString roborockStorage.serverUid} ${toString roborockStorage.serverGid} -"
          ]
          (lib.mkIf (cfg.role == "server") ([
            # Host dir for the Postgres static PV (LiteLLM key store).
            # Pre-owned by uid 999 (the postgres image user) so the non-root
            # pod can write it — the cluster's non-root policy forbids a root
            # chown initContainer, and local-path PVs are root-owned. See
            # k8s/manifests/local-pvs.yaml.
            "d /var/lib/postgres-data 0700 999 999 -"
          # The wiki's PV is one host directory mounted into both workloads by
          # subPath, so both subdirectories are pre-owned here. Same reason as
          # postgres above: these pods cannot chown for themselves, and
          # BookStack's own root-at-init chown runs on a directory it first has
          # to be able to write.
          "d ${wikiStorage.hostPath} 0755 root root -"
          "d ${wikiStorage.hostPath}/mysql 0750 ${toString wikiStorage.databaseUid} ${toString wikiStorage.databaseGid} -"
          "d ${wikiStorage.hostPath}/bookstack 0770 ${toString wikiStorage.bookstackUid} ${toString wikiStorage.bookstackGid} -"
          # Each forecats volume points at one of these: a local PV whose host path
          # is absent leaves its pod in ContainerCreating saying only that the host
          # directory does not exist. The mode and owner of each come from
          # `forecatsVolumeDirectory` above, the same expression the chart values
          # carry the ownership in, so the uid the pods run as and the uid the
          # directory belongs to are one number written once. A volume that says it
          # creates no directory (the store, which Nix owns) is left out of this
          # list rather than chmod'd by the system manager.
          "d /var/lib/forecats 0755 root root -"
        ]
        ++ map (name: let
          v = forecatsVolume name;
          d = forecatsVolumeDirectory name;
        in "d ${v.hostPath} ${d.mode} ${toString d.uid} ${toString d.gid} -")
        (builtins.filter (name: (forecatsVolume name).createDirectory) forecatsVolumeNames)))
        ];

        # Monitoring secrets (mjolnir-decryptable). Consumed by the rendered
        # kps values (telegram) + the grafana admin Secret (grafanaPw) above.
        sops.secrets = lib.mkIf (cfg.role == "server") {
          "services/monitoring/grafana-admin-password" = {
            sopsFile = ./homelab/homelab-secrets.yaml;
          };
          "services/monitoring/telegram-bot-token" = {
            sopsFile = ./homelab/homelab-secrets.yaml;
          };
          "services/monitoring/telegram-chat-id" = {
            sopsFile = ./homelab/homelab-secrets.yaml;
          };
          # LiteLLM gateway: master key gates /key/* (just mint-key); the
          # postgres password backs the key store. Both feed the litellm-keys
          # Secret (default ns) the gateway + postgres pods read.
          "services/ai/litellm/master-key" = {
            sopsFile = ./homelab/homelab-secrets.yaml;
          };
          "services/ai/litellm/postgres-password" = {
            sopsFile = ./homelab/homelab-secrets.yaml;
          };
          # Pod API key: authenticates llama-server (LLAMA_API_KEY) + the
          # gateway's OPENAI_API_KEY. Lives in homelab-secrets-ai.yaml (not
          # homelab-secrets.yaml) so it can be re-encrypted from this machine.
          "services/ai/litellm/pod-api-key" = {
            sopsFile = ./homelab/homelab-secrets-ai.yaml;
          };
          # Metrics key: authenticates the Prometheus scrape of the gateway's
          # /metrics (require_auth_for_metrics_endpoint: true). Minted with
          # key_alias "metrics"; same file so it can be re-encrypted from this
          # machine.
          "services/ai/litellm/metrics-key" = {
            sopsFile = ./homelab/homelab-secrets-ai.yaml;
          };
          # Wiki (BookStack). Deliberately a different sops file from every
          # secret above: homelab-wiki-secrets.yaml is encrypted to the human
          # and mjolnir only, so the wiki's database password and OIDC client
          # secret are not decryptable on roque, which holds the IdP, the NAS
          # mount and n8n's credential store.
          "services/wiki/app-key" = {
            sopsFile = ./homelab/homelab-wiki-secrets.yaml;
          };
          "services/wiki/db-password" = {
            sopsFile = ./homelab/homelab-wiki-secrets.yaml;
          };
          "services/wiki/oidc-client-id" = {
            sopsFile = ./homelab/homelab-wiki-secrets.yaml;
          };
          "services/wiki/oidc-client-secret" = {
            sopsFile = ./homelab/homelab-wiki-secrets.yaml;
          };
          # Roborock (local_roborock_server). Same recipient shape as the
          # wiki's file — the human and mjolnir, NOT roque — because the
          # oneshot that assembles the config runs on mjolnir; roque only
          # sees the resulting Secret through etcd. Separate file so the
          # vacuum's credentials are not decryptable alongside every other
          # homelab secret, and can be rotated alone.
          "services/roborock/admin-password-hash" = {
            sopsFile = ./homelab/homelab-roborock-secrets.yaml;
          };
          "services/roborock/session-secret" = {
            sopsFile = ./homelab/homelab-roborock-secrets.yaml;
          };
          "services/roborock/protocol-login-email" = {
            sopsFile = ./homelab/homelab-roborock-secrets.yaml;
          };
          "services/roborock/protocol-pin-hash" = {
            sopsFile = ./homelab/homelab-roborock-secrets.yaml;
          };
          "services/roborock/acme-email" = {
            sopsFile = ./homelab/homelab-roborock-secrets.yaml;
          };
          "services/roborock/cloudflare-token" = {
            sopsFile = ./homelab/homelab-roborock-secrets.yaml;
          };
          # cert-manager's DNS-01 solver reads the SAME Cloudflare token
          # roborock's ACME renews with. `key` is the YAML path inside the
          # roborock file (sops-nix walks it on `/`); the declaration name only
          # picks this /run/secrets path. So one sops edit + one deploy rotates
          # both consumers together, and the rotation that clears one side and
          # not the other is what the Certificate's renewal alert exists to catch.
          "services/cert-manager/cloudflare-token" = {
            sopsFile = ./homelab/homelab-roborock-secrets.yaml;
            key = "services/roborock/cloudflare-token";
          };
          # The forecats place and its private calendar address. A fourth file
          # rather than more keys in homelab-secrets.yaml: sops re-encrypts a
          # whole file at once, so the household's coordinates and calendar
          # address get their own rotation and their own diff, and the two
          # things that identify the household are visible as one unit.
          #
          # One declaration per key `forecatsSecret.keys` names, and every one of
          # them is read by the nightly: sops-nix decrypts every declared secret
          # during activation, before the apply oneshot runs and with no pass left
          # to skip, so a declaration nothing reads is still a host-wide deploy
          # dependency.
          "services/forecats/calendar-feeds" = {
            sopsFile = ./homelab/homelab-forecats-secrets.yaml;
          };
          # The gateway key the occasion researcher sends with every request.
          # Minted with `just mint-key forecats`, which stores the same value in
          # the gateway's own database — this copy exists so the render pod gets
          # it through the same Secret as the place and feeds rather than a
          # second credential path.
          "services/forecats/gateway-key" = {
            sopsFile = ./homelab/homelab-forecats-secrets.yaml;
          };
          # The pipeline's `--latitude`/`--longitude`/`--timezone`, filled by the
          # owner on 2026-11-27.
          "services/forecats/place-latitude" = {
            sopsFile = ./homelab/homelab-forecats-secrets.yaml;
          };
          "services/forecats/place-longitude" = {
            sopsFile = ./homelab/homelab-forecats-secrets.yaml;
          };
          "services/forecats/place-timezone" = {
            sopsFile = ./homelab/homelab-forecats-secrets.yaml;
          };
        };
        # Materialise secrets in the activation script (setupSecrets) instead of
        # a systemd oneshot at boot — the aiChart activation script below reads
        # them and must run after they exist.
        sops.useSystemdActivation = lib.mkIf (cfg.role == "server") false;

        services.k3s = {
          # mkDefault so an agent host can override it: two plain assignments
          # to this option are a module-system conflict, not an override.
          role = lib.mkDefault "server";
          # The chart values are a server concern: they feed the render the
          # activation applies. Lean: no metrics-server (model pods expose
          # their own --metrics later); traefik + coredns kept (LAN-name
          # ingress).
          appChartValues = lib.mkIf (cfg.role == "server") chartBuildValuesText;
          disable = lib.mkIf (cfg.role == "server") [ "metrics-server" ];

          # Stable label for the local PVs' nodeAffinity
          # (k8s/manifests/local-pvs.yaml): selecting on kubernetes.io/hostname
          # would orphan all PVs on a node rename.
          # nvidia.com/gpu.present=true is the conventional GPU-node label the
          # dcgm-exporter chart's daemonset nodeSelector matches on (the
          # nvidia-container-toolkit only sets nixos-nvidia-cdi=enabled, which
          # the chart doesn't know about — without this label DCGM schedules 0
          # replicas). Set here so it's stable and under our control.
          nodeLabel = lib.mkIf (cfg.role == "server") [
            "storage=mjolnir"
            "nvidia.com/gpu.present=true"
          ];

          # containerd nvidia runtime: pods set runtimeClassName: nvidia +
          # env NVIDIA_VISIBLE_DEVICES=<gpu> to get a SPECIFIC GPU (the runtime
          # injects the nix-store driver libs).
          containerdConfigTemplate = lib.mkIf (cfg.role == "server") ''
            {{ template "base" . }}

            [plugins."io.containerd.grpc.v1.cri".containerd.runtimes.nvidia]
              runtime_type = "io.containerd.runc.v2"
              [plugins."io.containerd.grpc.v1.cri".containerd.runtimes.nvidia.options]
                BinaryName = "${nvidiaRuntime}"
          '';

          # k8s manifests auto-applied by k3s: the nvidia RuntimeClass (so pods can
          # set runtimeClassName: nvidia) and local PVs for /nix/store +
          # /var/lib/llama-models (PSS-restricted safe, no raw hostPath in pods).
          manifests = {
            nvidia-runtimeclass = {
              source = "${k8sDir}/manifests/nvidia-runtimeclass.yaml";
            };
            local-pvs = {
              source = "${k8sDir}/manifests/local-pvs.yaml";
            };
            wiki-pvs = {
              source = wikiPvManifest;
            };
            roborock-pvs = {
              source = roborockPvManifest;
            };
            forecats-pvs = {
              source = forecatsPvManifest;
            };
          };
        };

        # Expose the rendered charts as toplevel dependencies so they land in
        # the system closure. The activation script below references them only
        # inside strings, which Nix does NOT track as a dependency on its own —
        # without this the paths are never built and the apply fails at deploy
        # time.
        system.build = lib.mkIf (cfg.role == "server")
          ({
            # kps chart (fetched .tgz) — rendered at activation, not build time.
            kpsChart = kpsChart;
            # cert-manager release manifest with its four image references
            # digest-pinned — split and applied at activation, not build time.
            certManagerManifest = certManagerManifestPinned;
            # Applied only from inside the oneshot's script string below, so
            # nothing else in the closure would build it (see the note above).
            forecatsClaimsManifest = forecatsClaimManifest;
            # Placeholder document only — the values are substituted at
            # activation, so no secret material reaches the store.
            forecatsSecretManifest = forecatsSecretManifest;
          }
          // lib.mapAttrs' (
            name: chart: lib.nameValuePair "${name}ChartRendered" chart
          ) (appChartRenders // monitoringChartRendered));

        # Apply the rendered loki/alloy/ai/dcgm charts, and render + apply kps,
        # as a systemd oneshot AFTER k3s is up. Runs as root, `k3s kubectl` picks
        # up /etc/rancher/k3s/k3s.yaml itself. kps is rendered HERE (not at build
        # time) because its alertmanager telegram creds + grafana admin password
        # come from sops, which only exist in /run/secrets/ at runtime.
        #
        # WHY a oneshot and not an activation script: NixOS runs activation
        # scripts BEFORE it restarts/starts units (switch order: stop units →
        # activate → … → restart/start units). So an activation script applies
        # the charts while k3s is still down on any deploy that restarts k3s —
        # the 60s retry loop was futile, and the `exit 1` aborted the whole
        # activation, leaving k3s stopped (the 2026-10-05 deploy failure). A
        # oneshot with After=k3s.service runs once k3s is up, so the apply
        # succeeds in the same deploy and a failure can't take the base system
        # (k3s) down. NixOS re-triggers the oneshot on every deploy that
        # changes the rendered charts (the script embeds them), so charts are
        # applied exactly when they change. The retry loop below covers k3s
        # taking a few seconds to become ready after (re)start.
        systemd.services.ai-chart-apply = lib.mkIf (cfg.role == "server") {
          description = "Apply k8s charts to k3s after k3s is ready";
          after = [ "k3s.service" ];
          requires = [ "k3s.service" ];
          wantedBy = [ "multi-user.target" ];
          serviceConfig = {
            Type = "oneshot";
            RemainAfterExit = true;
          };
          # k3s + helm + envsubst aren't on the oneshot's default PATH, so use
          # full binary paths. Runs after sops-nix materialises /run/secrets
          # (setupSecrets, in the activation phase) and after k3s is up.
          script = ''
            KCTL="${pkgs.k3s}/bin/k3s kubectl"
            CLUSTER_CIDR="${clusterCidr}"
            CURL="${scrapeCurl}"
            HELM="${pkgs.kubernetes-helm}/bin/helm"
            KPS_CHART="${kpsChart}"
            CERT_MANAGER_MANIFEST="${certManagerManifestPinned}"
            KPS_VALUES_SRC="${k8sDir}/apps/monitoring/values/kube-prometheus-stack.yaml"
            ENVSUBST="${pkgs.envsubst}/bin/envsubst"
            TAR="${pkgs.gnutar}/bin/tar"
            YQ="${pkgs.yq}/bin/yq"
            OPENSSL="${pkgs.openssl}/bin/openssl"
            # Both service-account tokens are minted for ten years: a shorter TTL
            # would need re-mint machinery (a controller, or a deploy hook that
            # renews the Secret) which this host deliberately doesn't run, which is
            # an accepted trade-off for a single-node homelab.
            TOKEN_DURATION="87600h"
            # tar -z spawns gzip as a child; it's not on the activation PATH.
            export PATH="${pkgs.gzip}/bin:$PATH"
            # pipefail: the create secret | label_all pipelines below must
            # fail if kubectl fails — label_all succeeds on empty input, so
            # without pipefail a failed create would leave an empty file and
            # the next apply pass would prune a live Secret.
            set -o pipefail
            # Exported: envsubst below reads them from the environment.
            export TELEGRAM_BOT_TOKEN="$(cat ${
              config.sops.secrets."services/monitoring/telegram-bot-token".path
            })"
            export TELEGRAM_CHAT_ID="$(cat ${config.sops.secrets."services/monitoring/telegram-chat-id".path})"
            [ -n "$TELEGRAM_BOT_TOKEN" ] || { echo "error: services/monitoring/telegram-bot-token sops secret is empty" >&2; exit 1; }
            [ -n "$TELEGRAM_CHAT_ID" ] || { echo "error: services/monitoring/telegram-chat-id sops secret is empty" >&2; exit 1; }
            GRAFANA_PW="$(cat ${config.sops.secrets."services/monitoring/grafana-admin-password".path})"
            LITELLM_MASTER="$(cat ${config.sops.secrets."services/ai/litellm/master-key".path})"
            PG_PASSWORD="$(cat ${config.sops.secrets."services/ai/litellm/postgres-password".path})"
            [ -n "$GRAFANA_PW" ] || { echo "error: services/monitoring/grafana-admin-password sops secret is empty" >&2; exit 1; }
            [ -n "$LITELLM_MASTER" ] || { echo "error: services/ai/litellm/master-key sops secret is empty" >&2; exit 1; }
            [ -n "$PG_PASSWORD" ] || { echo "error: services/ai/litellm/postgres-password sops secret is empty" >&2; exit 1; }
            # Percent-encode the password before embedding it in the DSN: an
            # unencoded @ : / % # in the sops value would malform the URL and
            # the gateway would silently lose its key store.
            urlencode() {
              local LC_ALL=C
              local s="$1" out="" c i
              for (( i=0; i<''${#s}; i++ )); do
                c="''${s:i:1}"
                case "$c" in
                  [a-zA-Z0-9.~_-]) out+="$c" ;;
                  *) out+="$(printf '%%%02X' "'$c")" ;;
                esac
              done
              printf '%s' "$out"
            }
            LITELLM_DB_URL="postgresql://litellm:$(urlencode "$PG_PASSWORD")@postgres.default.svc.cluster.local:5432/litellm"
            # Pod API key for llama.cpp /metrics auth: single source of truth is
            # the sops secret (litellm-keys/pod-api-key in the cluster). Not
            # grepped out of the rendered YAML — a chart change to the key's
            # wiring would yield an empty key and a silent --from-literal=token=""
            # (ai-fleet ServiceMonitor 401s, no error).
            POD_API_KEY="$(cat ${config.sops.secrets."services/ai/litellm/pod-api-key".path})"
            [ -n "$POD_API_KEY" ] || { echo "error: services/ai/litellm/pod-api-key sops secret is empty" >&2; exit 1; }
            # Metrics key for the gateway /metrics scrape (dedicated key,
            # key_alias "metrics"; same rationale as the pod API key above).
            METRICS_KEY="$(cat ${config.sops.secrets."services/ai/litellm/metrics-key".path})"
            [ -n "$METRICS_KEY" ] || { echo "error: services/ai/litellm/metrics-key sops secret is empty" >&2; exit 1; }
            # The Cloudflare token cert-manager's DNS-01 solver uses, from the
            # second sops declaration — the same value roborock's ACME renews
            # with. An empty value is judged the way roborock judges its own:
            # the solver Secret's create and the cert-manager passes are
            # skipped loudly and the rest of the generation lands, because an
            # empty secret is a mistake and not a state of the world.
            CERT_MANAGER_CF_TOKEN="$(cat ${config.sops.secrets."services/cert-manager/cloudflare-token".path})"
            [ -n "$CERT_MANAGER_CF_TOKEN" ] || echo "cert-manager: error: services/cert-manager/cloudflare-token decrypted empty; skipping the solver Secret create and the cert-manager apply pass; the live cloudflare-api-token stays in place and the rest of the generation lands" >&2

            # The household's place and private calendar address. Encoded to
            # base64 here and substituted into the Secret document below, so
            # the values reach neither kubectl's argv (visible in ps for the
            # whole activation) nor a rendered manifest in the store. The
            # 'unset' placeholder is an allowed state — the scope ships before
            # the owner fills it in — so it warns and carries on: the render
            # pod refuses the nightly run with its own config error and the
            # last published panel stays where it is.
            ${forecatsSecretReads}

            # Wiki secrets. The Pocket ID OIDC client is created by hand, so a
            # fresh scope ships the two client values as the literal string
            # "unset". All four values below are read on activation and
            # judged on two separate states, and the two states fail
            # differently: the sentinel is an allowed configuration, so seeing
            # it skips the whole wiki pass, loudly, and everything else still
            # applies — deploying BookStack against a client that does not
            # exist produces a login redirect to an error page, which reads as
            # a broken wiki rather than an unconfigured one. An empty value is
            # never allowed either: it skips the wiki pass loudly (below) and
            # lets the rest of the generation land — the unit exits 0 — because
            # an empty secret is a mistake and not a state of the world.
            ${wikiSecretReads}
            WIKI_DEPLOY=1
            WIKI_SKIP_REASON=""
            WIKI_UNSET_SEEN=0
            for wv in ${wikiSecretSentinelPairs}; do
              [ -n "''${wv#*:}" ] || { echo "wiki: error: services/wiki sops secret ''${wv%%:*} is empty; skipping the wiki pass" >&2; WIKI_DEPLOY=0; WIKI_SKIP_REASON="''${WIKI_SKIP_REASON:+''$WIKI_SKIP_REASON; }sops secret ''${wv%%:*} is empty"; }
              [ "''${wv#*:}" = "unset" ] && [ "$WIKI_UNSET_SEEN" = "0" ] && { WIKI_DEPLOY=0; WIKI_UNSET_SEEN=1; WIKI_SKIP_REASON="''${WIKI_SKIP_REASON:+''$WIKI_SKIP_REASON; }OIDC client values are still the 'unset' sentinel; create the Pocket ID client, put its id and secret into nix/services/homelab/homelab-wiki-secrets.yaml, and re-activate"; }
            done

            # Roborock secrets, judged the same way as the wiki's: empty is a
            # mistake, all-'unset' means "not configured yet" (the RUNBOOK's
            # step 2 has the hash-generation commands), and either state
            # skips the roborock pass loudly while the unit stays green.
            ${roborockSecretReads}
            ROBOROCK_DEPLOY=1
            ROBOROCK_SKIP_REASON=""
            ROBOROCK_UNSET_SEEN=0
            for rv in ${roborockSecretSentinelPairs}; do
              [ -n "''${rv#*:}" ] || { echo "roborock: error: services/roborock sops secret ''${rv%%:*} is empty; skipping the roborock pass" >&2; ROBOROCK_DEPLOY=0; ROBOROCK_SKIP_REASON="''${ROBOROCK_SKIP_REASON:+''$ROBOROCK_SKIP_REASON; }sops secret ''${rv%%:*} is empty"; }
              [ "''${rv#*:}" = "unset" ] && [ "$ROBOROCK_UNSET_SEEN" = "0" ] && { ROBOROCK_DEPLOY=0; ROBOROCK_UNSET_SEEN=1; ROBOROCK_SKIP_REASON="''${ROBOROCK_SKIP_REASON:+''$ROBOROCK_SKIP_REASON; }sops values are still the 'unset' sentinel; fill nix/services/homelab/homelab-roborock-secrets.yaml (k8s/apps/roborock/RUNBOOK.md step 2) and re-activate"; }
            done

            # Every resource this script applies carries the managed-by label,
            # and each `kubectl apply --prune` pass is scoped to it, so a prune
            # can never delete anything outside our charts (k3s built-ins,
            # other workloads). Each pass needs its own prune-group label:
            # `apply --prune -l` deletes EVERY resource matching the selector
            # that is not in that pass's file, so two passes sharing a
            # selector would delete each other's resources, and the pruner
            # only lists namespaced resources in the namespaces its file
            # visits. The kps CRDs are server-side applied (their
            # openAPIV3Schema overflows the client-side last-applied
            # annotation) and `--server-side --prune` is alpha/rejected, so
            # they get the managed label only and are applied without prune.
            MANAGED="app.kubernetes.io/managed-by=nixos-k3s"
            SEL_CLUSTER="$MANAGED,mjolnir/prune-group=cluster"
            SEL_DEFAULT="$MANAGED,mjolnir/prune-group=default"
            SEL_MONITORING="$MANAGED,mjolnir/prune-group=monitoring"
            SEL_KUBE_SYSTEM="$MANAGED,mjolnir/prune-group=kube-system"
            SEL_GPU="$MANAGED,mjolnir/prune-group=gpu"
            SEL_WIKI="$MANAGED,mjolnir/prune-group=wiki"
            SEL_ROBOROCK="$MANAGED,mjolnir/prune-group=roborock"
            SEL_FORECATS="$MANAGED,mjolnir/prune-group=forecats"
            SEL_CERT_MANAGER="$MANAGED,mjolnir/prune-group=cert-manager"
            # The wildcard cert's three CR instances join no scope bundle: applied
            # with the cluster/kube-system passes they would be created before the
            # cert-manager webhook can admit them, so each scope carries its own
            # group and both halves wait behind the gate in the apply chain.
            SEL_CERT_MANAGER_OBJECTS_CLUSTER="$MANAGED,mjolnir/prune-group=cert-manager-objects-cluster"
            SEL_CERT_MANAGER_OBJECTS_KUBE_SYSTEM="$MANAGED,mjolnir/prune-group=cert-manager-objects-kube-system"
            PRUNE_ALLOWLIST=(
${lib.concatMapStringsSep "\n" (entry: "            ${entry}") pruneAllowlist}
            )
            # $1 = prune group, $2 = jq select, remaining args = manifest
            # files. Stamps every doc (and every item of a v1 List) with the
            # managed-by + prune-group labels.
            # -y --explicit-start: emit YAML with a --- per document. The
            # python yq defaults to a JSON stream (concatenated objects, no
            # separators), which kubectl apply rejects ("apiVersion not set,
            # kind not set").
            # select(.apiVersion != null): drop comment-only docs that helm
            # leaves behind for disabled templates (e.g. dcgm-exporter's
            # tls-secret / web-config) — they have no apiVersion and kubectl
            # rejects them.
            label_all() {
              local group="$1" sel="$2"
              shift 2
              "$YQ" -y --explicit-start "select($sel) | select(.apiVersion != null) | (if .kind == \"List\" then .items |= map(.metadata.labels = ((.metadata.labels // {}) + {\"app.kubernetes.io/managed-by\":\"nixos-k3s\",\"mjolnir/prune-group\":\"$group\"})) else .metadata.labels = ((.metadata.labels // {}) + {\"app.kubernetes.io/managed-by\":\"nixos-k3s\",\"mjolnir/prune-group\":\"$group\"}) end)" "$@"
            }
            # Managed label only (kps CRDs: outside the prune scope, see above).
            label_managed() {
              "$YQ" -y --explicit-start "select(.apiVersion != null) | .metadata.labels = ((.metadata.labels // {}) + {\"app.kubernetes.io/managed-by\":\"nixos-k3s\"})" "$@"
            }
            # apply --prune scoped to $1 (selector) and $2 (namespace; empty =
            # cluster scope); remaining args = manifest files.
            apply_pruned() {
              local sel="$1" ns="$2"
              shift 2
              local pargs=() fargs=()
              for r in "''${PRUNE_ALLOWLIST[@]}"; do pargs+=("--prune-allowlist=$r"); done
              # kubectl apply needs -f for each manifest file (positional args
              # are rejected: "Unexpected args").
              for f in "$@"; do fargs+=("-f" "$f"); done
              if [ -n "$ns" ]; then
                $KCTL apply --prune -n "$ns" -l "$sel" "''${pargs[@]}" "''${fargs[@]}"
              else
                $KCTL apply --prune -l "$sel" "''${pargs[@]}" "''${fargs[@]}"
              fi
            }
            # $1 = file, $2 = the step that should have filled it. The wiki
            # pass is non-fatal, so a failure here must name its step: for an
            # empty document there is nothing in the output above — every
            # command in the pipeline can exit 0 on empty input, so the
            # generic guard line is the only signal an operator gets.
            nonempty() {
              local f="$1" step="$2"
              [ -s "$f" ] || { echo "error: $step left $f empty" >&2; return 1; }
            }

            # Idempotently ensure the gateway's key store knows the dedicated
            # metrics key. The litellm ServiceMonitor presents the sops
            # metrics-key value as a bearer token, but with
            # require_auth_for_metrics_endpoint the gateway checks the key
            # against its Postgres key store — a key that exists only in sops
            # gets 401 (the 2026-10-05 dashboards-outage root cause). A plain
            # virtual key is NOT enough: the /metrics route check is proxy-admin
            # only, and the sanctioned non-admin path is allowed_routes
            # (verified against litellm v1.102.1: /key/generate with the fixed
            # key value + allowed_routes ["/metrics"] -> /metrics/ 200).
            # Probes the gateway's hostPort 8000 directly (the oneshot runs on
            # the single node); the trailing slash matters (307 without it).
            # A fresh Postgres PVC self-heals: the key is re-registered on the
            # next activation. Returns non-zero on failure so the retry loop
            # below re-runs the (idempotent) applies and retries registration.
            register_metrics_key() {
              local gw="http://127.0.0.1:8000" code
              code="$($CURL -s -o /dev/null -w '%{http_code}' --max-time 10 \
                    -H "Authorization: Bearer $METRICS_KEY" "$gw/metrics/" 2>/dev/null)"
              [ "$code" = "200" ] && return 0
              # Register: fixed key value from sops (== the ServiceMonitor token),
              # alias "metrics", allowed_routes ["/metrics"]. Both keys go to
              # 0600 files (curl config + JSON bodies), never argv.
              # Two cases (both verified against v1.102.1):
              #   - key exists but lacks allowed_routes (registered without it,
              #     or sops value rotated onto an existing alias): /key/update
              #     sets the routes. /key/generate would 400 on the alias.
              #   - key absent entirely (fresh Postgres PVC): /key/generate with
              #     the fixed value mints it in one shot. /key/update would 404.
              # Try update first, fall through to generate on 404.
              ( umask 077
                printf 'header = "Authorization: Bearer %s"\n' "$LITELLM_MASTER" > "$T/gateway-curl.conf"
                printf '{"key":"%s","allowed_routes":["/metrics"]}' "$METRICS_KEY" \
                    > "$T/metrics-key-update.json"
                printf '{"key":"%s","key_alias":"metrics","allowed_routes":["/metrics"]}' "$METRICS_KEY" \
                    > "$T/metrics-key-register.json"
              )
              code="$($CURL -s -o /dev/null -w '%{http_code}' --max-time 10 \
                    -K "$T/gateway-curl.conf" -H "Content-Type: application/json" \
                    -d @"$T/metrics-key-update.json" "$gw/key/update" 2>/dev/null)"
              if [ "$code" != "200" ]; then
                code="$($CURL -s -o /dev/null -w '%{http_code}' --max-time 10 \
                      -K "$T/gateway-curl.conf" -H "Content-Type: application/json" \
                      -d @"$T/metrics-key-register.json" "$gw/key/generate" 2>/dev/null)"
              fi
              if [ "$code" != "200" ]; then
                echo "warning: metrics-key registration returned HTTP $code (will retry)" >&2
                return 1
              fi
              code="$($CURL -s -o /dev/null -w '%{http_code}' --max-time 10 \
                    -H "Authorization: Bearer $METRICS_KEY" "$gw/metrics/" 2>/dev/null)"
              if [ "$code" != "200" ]; then
                echo "warning: gateway still rejects the metrics key after registration (HTTP $code; will retry)" >&2
                return 1
              fi
              echo "metrics key registered with the gateway (key_alias: metrics)" >&2
              return 0
            }

            # Fill the sops placeholders in the values, render kps, and build the
            # grafana admin Secret. Done in a temp dir so nothing leaks to the store.
            T=$(mktemp -d)
            trap 'rm -rf "$T"' EXIT
            # Fail fast on render-phase failures: a failed render produces
            # empty files, and the monitoring prune pass below would then
            # delete EVERY managed resource in monitoring/ (the whole kps
            # stack). set -e covers the render section only; the apply loop
            # keeps its own retry semantics (set +e before it).
            set -e
            # envsubst fills the sops placeholders (sed broke on tokens
            # containing |, & or \). The SHELL-FORMAT arg restricts
            # substitution to the two placeholders, so any other $ in the
            # values file is left alone.
            $ENVSUBST "''${TELEGRAM_BOT_TOKEN} ''${TELEGRAM_CHAT_ID}" < "$KPS_VALUES_SRC" > "$T/kps-values.yaml"
            [ -s "$T/kps-values.yaml" ] || { echo "error: envsubst produced empty kps-values.yaml" >&2; exit 1; }
            # Render the kps templates (CRs + workloads) WITHOUT --include-crds;
            # the CRDs are extracted from the chart and applied separately below.
            $HELM template ${kpsRelease} "$KPS_CHART" -f "$T/kps-values.yaml" \
                --namespace monitoring > "$T/kps-rendered.yaml"
            [ -s "$T/kps-rendered.yaml" ] || { echo "error: helm template produced empty kps-rendered.yaml" >&2; exit 1; }
            $TAR -xzf "$KPS_CHART" -C "$T"
            # CRDs ship in the chart's `crds` dependency subchart.
            KPS_CRDS="$T/kube-prometheus-stack/charts/crds/crds"

            # CRDs are server-side applied: their openAPIV3Schema overflows the
            # 262144-byte last-applied-configuration annotation, so client-side
            # apply rejects them ("metadata.annotations: Too long"). The CRs are
            # client-side applied: server-side apply's typed patch rejects fields
            # the CRD schema doesn't declare (e.g. Prometheus
            # spec.storage.volumeClaimTemplate.resources), while client-side apply
            # just prunes them. --force-conflicts: we are the sole manager.
            # The operator detects CRDs only at startup; on a fresh install it
            # starts before the CRDs land and disables the prometheus/alertmanager
            # controllers forever, so restart it after the CRDs are in place —
            # but only when the CRDs were newly created (a restart on every
            # activation would flap the operator for no reason).
            #
            # Label + split every manifest by prune scope. The kps render
            # spans monitoring/ (workloads + CRs), kube-system/ (the coredns
            # Service) and cluster scope (CRs/CRBs/webhooks); the v1 List
            # (additionalServiceMonitors) is all-monitoring and stays whole.
            [ -n "$(ls "$KPS_CRDS"/* 2>/dev/null)" ] || { echo "error: no CRD files found in $KPS_CRDS" >&2; exit 1; }
            label_managed "$KPS_CRDS"/* > "$T/crds.json"
            label_all monitoring ".kind == \"List\" or .metadata.namespace == \"monitoring\"" "$T/kps-rendered.yaml" > "$T/monitoring-kps.json"
            label_all kube-system ".metadata.namespace == \"kube-system\"" "$T/kps-rendered.yaml" > "$T/kube-system-kps.json"
            label_all cluster ".kind != \"List\" and .metadata.namespace == null" "$T/kps-rendered.yaml" > "$T/cluster-kps.json"
            # cert-manager: split by the namespaces the vendored manifest bakes
            # into its objects — cert-manager/ (the workloads), kube-system/
            # (the leader-election RBAC the controllers point at with
            # --leader-election-namespace), and cluster scope (the Namespace
            # object, the ClusterRoles/bindings and the two webhook
            # configurations) — each joining the pass that owns that scope.
            $YQ -y 'select(.kind == "CustomResourceDefinition")' "$CERT_MANAGER_MANIFEST" > "$T/cert-manager-crds.yaml"
            $YQ -y 'select(.kind != "CustomResourceDefinition" and .metadata.namespace == "cert-manager")' "$CERT_MANAGER_MANIFEST" > "$T/cert-manager-ns.yaml"
            $YQ -y 'select(.kind != "CustomResourceDefinition" and .metadata.namespace == "kube-system")' "$CERT_MANAGER_MANIFEST" > "$T/cert-manager-kube-system.yaml"
            $YQ -y 'select(.kind != "CustomResourceDefinition" and .metadata.namespace == null)' "$CERT_MANAGER_MANIFEST" > "$T/cert-manager-cluster.yaml"
            label_managed "$T/cert-manager-crds.yaml" > "$T/cert-manager-crds.json"
            label_all cert-manager "true" "$T/cert-manager-ns.yaml" > "$T/cert-manager.json"
            label_all kube-system "true" "$T/cert-manager-kube-system.yaml" > "$T/cert-manager-kube-system.json"
            label_all cluster "true" "$T/cert-manager-cluster.yaml" > "$T/cert-manager-cluster.json"
            # The wildcard cert (k8s/manifests/wildcard-cert.yaml), split by kind so
            # each document joins a pass that can place it; each half carries its
            # own prune group (SEL_CERT_MANAGER_OBJECTS_CLUSTER /
            # SEL_CERT_MANAGER_OBJECTS_KUBE_SYSTEM) because the two apply passes
            # must not share a selector. Not the services.k3s.manifests set: k3s
            # applies that at node start, before this oneshot has installed the
            # cert-manager CRDs, and it sits outside every prune pass.
            label_all cert-manager-objects-cluster ".kind == \"ClusterIssuer\"" ${k8sDir}/manifests/wildcard-cert.yaml > "$T/cert-manager-objects-cluster.json"
            label_all cert-manager-objects-kube-system ".kind == \"Certificate\" or .kind == \"TLSStore\"" ${k8sDir}/manifests/wildcard-cert.yaml > "$T/cert-manager-objects-kube-system.json"
            # Every split below names kinds by hand, so a document in the source
            # file matching none of them is dropped from every bundle and reaches no
            # cluster — and the [ -s ] guards on those bundles cannot see it, because
            # each stays green on the file's other documents. Comparing the union of
            # the bundles against the source file is what catches that. A green run
            # claims every document landed in exactly one bundle, not in the right
            # one: a new document is a scope decision, made by extending one of the
            # selectors.
            doc_ids() {
              "$YQ" -r 'select(.apiVersion != null) | .kind + "/" + (.metadata.name // "")' "$@" | LC_ALL=C sort
            }
            [ "$(doc_ids ${k8sDir}/manifests/wildcard-cert.yaml)" = "$(doc_ids "$T/cert-manager-objects-cluster.json" "$T/cert-manager-objects-kube-system.json")" ] || {
              echo "error: the two cert-manager-objects bundles do not account for every document in ${k8sDir}/manifests/wildcard-cert.yaml" >&2
              exit 1
            }
            # The ServiceMonitor stands in cert-manager/ to select the cert-manager
            # controller Service in its own namespace; the renewal alerts are a
            # monitoring/ PrometheusRule carrying the release label this cluster's
            # Prometheus selects rules by.
            label_all cert-manager "true" ${k8sDir}/manifests/cert-manager-servicemonitor.yaml > "$T/cert-manager-wildcard-sm.json"
            # The egress policy is a namespaced object in cert-manager/, so it
            # joins this pass rather than a new prune group — and first in the
            # bundle the pass applies, because a namespace no policy selects is
            # DEFAULT ALLOW and a policy landing after the workloads would leave
            # them open until the next activation.
            label_all cert-manager "true" ${k8sDir}/manifests/cert-manager-networkpolicy.yaml > "$T/cert-manager-netpol.json"
            # kpsRelease is the one source for the release label the chart's
            # Prometheus selects rules by; the manifest carries no copy.
            $YQ -y ".metadata.labels.release = \"${kpsRelease}\"" ${k8sDir}/manifests/wildcard-cert-alerts.yaml > "$T/wildcard-cert-alerts.yaml"
            label_all monitoring "true" "$T/wildcard-cert-alerts.yaml" > "$T/monitoring-wildcard-alerts.json"
            # Same release-label stamping for the wiki egress-probe alert: the
            # chart's render has no source for the release label, and a second
            # copy could drift (see the manifest's header).
            $YQ -y ".metadata.labels.release = \"${kpsRelease}\"" ${k8sDir}/manifests/wiki-oidc-egress-alerts.yaml > "$T/wiki-oidc-egress-alerts.yaml"
            # The expr's namespace is a literal in the manifest (render-time
            # substitution was rejected as fragile); it must stay
            # wikiStorage.claimNamespace, or the alert watches an empty
            # namespace and never fires — the grep fails the generation.
            grep -q "namespace=\"${wikiStorage.claimNamespace}\"" "$T/wiki-oidc-egress-alerts.yaml" || { echo "error: k8s/manifests/wiki-oidc-egress-alerts.yaml hardcodes a namespace that no longer matches wikiStorage.claimNamespace; update the expr" >&2; exit 1; }
            label_all monitoring "true" "$T/wiki-oidc-egress-alerts.yaml" > "$T/monitoring-wiki-alerts.json"
            # kubelet SA (monitoring/) + RBAC (cluster scope) split. Both the
            # ClusterRoleBinding AND its ClusterRole come from the manifest —
            # extracting only the binding left the roleRef dangling when the
            # role lived only in the manifest (the 2026-10-05 kubelet 403).
            label_all monitoring ".kind == \"ServiceAccount\"" ${k8sDir}/manifests/kubelet-monitoring.yaml > "$T/monitoring-kubelet-sa.json"
            label_all cluster ".kind == \"ClusterRoleBinding\" or .kind == \"ClusterRole\"" ${k8sDir}/manifests/kubelet-monitoring.yaml > "$T/cluster-kubelet-crb.json"
            # kube-reader (k8s/manifests/kube-reader.yaml), split the same way.
            # Its ServiceAccount joins the kube-system pass instead of sitting
            # outside every pass: a pass that owns an object is a pass that
            # deletes it when the manifest goes, and kube-system/ is a namespace
            # with a pass already, so no selector of its own has to be invented.
            # The binding AND the role both come from the manifest — extracting
            # only the binding is the dangling roleRef above.
            label_all kube-system ".kind == \"ServiceAccount\"" ${k8sDir}/manifests/kube-reader.yaml > "$T/kube-system-kube-reader-sa.json"
            label_all cluster ".kind == \"ClusterRoleBinding\" or .kind == \"ClusterRole\"" ${k8sDir}/manifests/kube-reader.yaml > "$T/cluster-kube-reader-rbac.json"
            [ "$(doc_ids ${k8sDir}/manifests/kube-reader.yaml)" = "$(doc_ids "$T/kube-system-kube-reader-sa.json" "$T/cluster-kube-reader-rbac.json")" ] || {
              echo "error: the two kube-reader bundles do not account for every document in ${k8sDir}/manifests/kube-reader.yaml" >&2
              exit 1
            }
            label_all default "true" ${appChartRenders.ai}/rendered.yaml ${k8sDir}/manifests/ai-networkpolicies.yaml > "$T/default-ai.json"
            label_all monitoring "true" ${monitoringChartRendered.loki}/rendered.yaml ${monitoringChartRendered.alloy}/rendered.yaml ${k8sDir}/manifests/cloud-model-rates.yaml ${k8sDir}/manifests/ai-model-metrics.yaml > "$T/monitoring-charts.json"
            # gpu/ pass: dcgm-exporter + its netpol + its ServiceMonitor
            # (standalone manifest, not a kps additionalServiceMonitor — the
            # chart renders those as one v1 List that cannot be split by
            # namespace, and the SM must live in gpu/ to select the pod).
            label_all gpu "true" ${monitoringChartRendered.dcgm}/rendered.yaml ${k8sDir}/manifests/dcgm-networkpolicy.yaml ${k8sDir}/manifests/dcgm-servicemonitor.yaml > "$T/gpu-charts.json"
            label_all wiki "true" ${appChartRenders.wiki}/rendered.yaml > "$T/wiki-chart.json"
            label_all roborock "true" ${appChartRenders.roborock}/rendered.yaml > "$T/roborock-chart.json"
            # The forecats Secret: the placeholder document built by nix, with
            # the base64 sops values substituted in. -no-unset makes a
            # placeholder with no exported variable an error rather than an
            # empty Secret value, and -no-empty the same for a value that
            # decrypted to nothing. Both stay fatal inside the gate because
            # neither is reachable from a sops value any more: an empty value
            # already cleared FORECATS_DEPLOY above, and this section runs under
            # set -e, where a forecats `exit` would take the six other
            # namespaces with it.
            : > "$T/forecats.json"
            if [ "$FORECATS_DEPLOY" = "1" ]; then
              $ENVSUBST -no-unset -no-empty < ${forecatsSecretManifest} > "$T/forecats-secret.yaml"
              [ -s "$T/forecats-secret.yaml" ] || { echo "error: envsubst produced empty forecats-secret.yaml" >&2; exit 1; }
              # The forecats pass carries the claims its own PVs are pre-bound to,
              # the Secret the render pod reads, the chart's render, and the fleet's
              # spec ConfigMap. All four or none: the pass prunes by selector, so a
              # document missing one of them deletes whatever the cluster already
              # holds of the other three.
              label_all forecats "true" ${forecatsClaimManifest} ${appChartRenders.forecats}/rendered.yaml "$T/forecats-secret.yaml" > "$T/forecats.json"
              # The spec ConfigMap travels by reference rather than by copy. The
              # claimer's pod wakes the model its own render is about to ask, and a
              # wake that finds no Deployment reads the pod spec out of --spec-dir -
              # a directory a ConfigMap volume can only fill from its own namespace,
              # which is why the object is selected out of the ai render instead of
              # a second template rendering the same specs. The selection reads the
              # same binding the ai chart renders the object under, so the name cannot
              # disagree with itself; what can disagree is whether the head-end was
              # rendered at all, and an empty selection is a claimer pod mounting a
              # ConfigMap no pass ever created. So the pass is skipped whole, naming
              # the render that owes the object, rather than applied with a pod that
              # sits in CreateContainerConfigError.
              label_all forecats ".kind == \"ConfigMap\" and .metadata.name == \"${swapk8sSpecsName}\"" ${appChartRenders.ai}/rendered.yaml > "$T/forecats-specs.yaml"
              if [ -s "$T/forecats-specs.yaml" ]; then
                cat "$T/forecats-specs.yaml" >> "$T/forecats.json"
              else
                forecats_skip "the ai render carries no ${swapk8sSpecsName} ConfigMap, which is where the claimer's wake reads the pod specs it creates a model from"
              fi
            fi
            cat "$T/cluster-kps.json" "$T/cluster-kubelet-crb.json" "$T/cluster-kube-reader-rbac.json" "$T/cert-manager-cluster.json" > "$T/cluster.yaml"
            cat "$T/monitoring-kubelet-sa.json" "$T/monitoring-kps.json" "$T/monitoring-charts.json" "$T/monitoring-wildcard-alerts.json" "$T/monitoring-wiki-alerts.json" > "$T/monitoring-static.json"
            cat "$T/kube-system-kps.json" "$T/cert-manager-kube-system.json" "$T/kube-system-kube-reader-sa.json" > "$T/kube-system.yaml"
            # Last line of defense: every apply pass reads one of these
            # bundles; an empty one means the render produced nothing for
            # that scope and the prune pass would delete it.
            [ -s "$T/cluster.yaml" ] || { echo "error: rendered cluster.yaml is empty" >&2; exit 1; }
            [ -s "$T/monitoring-static.json" ] || { echo "error: rendered monitoring-static.json is empty" >&2; exit 1; }
            [ -s "$T/kube-system.yaml" ] || { echo "error: rendered kube-system.yaml is empty" >&2; exit 1; }
            [ -s "$T/default-ai.json" ] || { echo "error: rendered default-ai.json is empty" >&2; exit 1; }
            [ -s "$T/gpu-charts.json" ] || { echo "error: rendered gpu-charts.json is empty" >&2; exit 1; }
            [ -s "$T/cert-manager-crds.json" ] || { echo "error: rendered cert-manager-crds.json is empty" >&2; exit 1; }
            [ -s "$T/cert-manager.json" ] || { echo "error: rendered cert-manager.json is empty" >&2; exit 1; }
            [ -s "$T/cert-manager-netpol.json" ] || { echo "error: rendered cert-manager-netpol.json is empty" >&2; exit 1; }
            # The bundle guards cannot see these two: cluster.yaml and
            # kube-system.yaml stay non-empty on kps documents when a
            # cert-manager split matches nothing.
            [ -s "$T/cert-manager-cluster.json" ] || { echo "error: rendered cert-manager-cluster.json is empty" >&2; exit 1; }
            [ -s "$T/cert-manager-kube-system.json" ] || { echo "error: rendered cert-manager-kube-system.json is empty" >&2; exit 1; }
            # The wildcard cert's four guarded bundles (two split from
            # wildcard-cert.yaml by scope, two rendered from their own manifests):
            # the bundle guards above stay non-empty on kps/cert-manager documents
            # when one of these matches nothing, so each is guarded on its own — an
            # empty one would let the prune pass delete the live object.
            [ -s "$T/cert-manager-objects-cluster.json" ] || { echo "error: rendered cert-manager-objects-cluster.json is empty" >&2; exit 1; }
            [ -s "$T/cert-manager-objects-kube-system.json" ] || { echo "error: rendered cert-manager-objects-kube-system.json is empty" >&2; exit 1; }
            [ -s "$T/cert-manager-wildcard-sm.json" ] || { echo "error: rendered cert-manager-wildcard-sm.json is empty" >&2; exit 1; }
            [ -s "$T/monitoring-wildcard-alerts.json" ] || { echo "error: rendered monitoring-wildcard-alerts.json is empty" >&2; exit 1; }
            [ -s "$T/monitoring-wiki-alerts.json" ] || { echo "error: rendered monitoring-wiki-alerts.json is empty" >&2; exit 1; }
            # The kube-reader halves are guarded on their own because the two
            # bundle guards above stay green on kps and cert-manager documents:
            # core/v1/ServiceAccount, ClusterRole and ClusterRoleBinding are all
            # in PRUNE_ALLOWLIST, so an empty half here is a live object the pass
            # deletes on the next activation, and nothing else in the run says so.
            [ -s "$T/kube-system-kube-reader-sa.json" ] || { echo "error: rendered kube-system-kube-reader-sa.json is empty" >&2; exit 1; }
            [ -s "$T/cluster-kube-reader-rbac.json" ] || { echo "error: rendered cluster-kube-reader-rbac.json is empty" >&2; exit 1; }
            # The last two guards skip their own pass instead of failing the
            # generation: wiki and forecats are optional services, and each owns
            # an apply pass that can be left out of this run whole. forecats is
            # only tested when its pass was still wanted, so a gap already
            # named above is not named twice.
            if [ ! -s "$T/forecats.json" ] && [ "$FORECATS_DEPLOY" = "1" ]; then
              forecats_skip "rendered forecats.json is empty"
            fi
            [ -s "$T/wiki-chart.json" ] || { echo "wiki: error: rendered wiki-chart.json is empty; skipping the wiki pass" >&2; WIKI_DEPLOY=0; WIKI_SKIP_REASON="''${WIKI_SKIP_REASON:+''$WIKI_SKIP_REASON; }rendered wiki-chart.json is empty"; }
            # Same posture as the wiki: an empty render skips the pass loudly
            # rather than failing the generation — a server that has never
            # onboarded a vacuum is not worth the monitoring stack behind it
            # in the chain.
            [ -s "$T/roborock-chart.json" ] || { echo "roborock: error: rendered roborock-chart.json is empty; skipping the roborock pass" >&2; ROBOROCK_DEPLOY=0; ROBOROCK_SKIP_REASON="''${ROBOROCK_SKIP_REASON:+''$ROBOROCK_SKIP_REASON; }rendered roborock-chart.json is empty"; }
            set +e

            # CIDR containment: is $2 (net/prefix) a subnet of $1? The node's
            # podCIDR is a /24 slice of the cluster-cidr (/16), so the firewall
            # rule (scoped to the full cluster-cidr) is a safe superset — we
            # only need the node's slice to fall inside it, not equal it.
            ip_to_int() {
              local ip="$1" a b c d
              IFS=. read -r a b c d <<< "$ip"
              echo $(( (a << 24) + (b << 16) + (c << 8) + d ))
            }
            cidr_contains() {
              local outer="$1" inner="$2"
              local outer_ip="''${outer%/*}" outer_prefix="''${outer#*/}"
              local inner_ip="''${inner%/*}" inner_prefix="''${inner#*/}"
              [ "$outer_prefix" -le "$inner_prefix" ] || return 1
              local mask=$(( (0xFFFFFFFF << (32 - outer_prefix)) & 0xFFFFFFFF ))
              [ $(( $(ip_to_int "$outer_ip") & mask )) -eq $(( $(ip_to_int "$inner_ip") & mask )) ]
            }

            WIKI_DATADIR_CHECKED=0
            # The kube-reader segment mints at most once per activation: the
            # latch is set the moment the apply+mint succeeds, before the
            # render runs, so a retry iteration never re-mints after a failed
            # render — the render's reason is already in the journal, and it is
            # retried on the next activation. Each unrecorded re-mint would
            # leave a superseded token valid until its TOKEN_DURATION expiry.
            KUBE_READER_MINTED=0

            # 150 x 2s = 5min: the API server can take well over 60s to be
            # ready after a fresh boot (large etcd, slow disk). A failed
            # apply persists until the next chart-changing activation, so
            # the bound is generous on purpose.
            for i in $(seq 1 150); do
              $KCTL get namespace monitoring >/dev/null 2>&1 || $KCTL create namespace monitoring
              $KCTL get namespace gpu >/dev/null 2>&1 || $KCTL create namespace gpu
              $KCTL get namespace wiki >/dev/null 2>&1 || $KCTL create namespace wiki
              $KCTL get namespace roborock >/dev/null 2>&1 || $KCTL create namespace roborock
              $KCTL get namespace ${forecatsNamespace} >/dev/null 2>&1 || $KCTL create namespace ${forecatsNamespace}
              $KCTL get namespace cert-manager >/dev/null 2>&1 || $KCTL create namespace cert-manager
              # The one signal in this stack that tells a wiped wiki from a
              # fresh one: the install record present, the datadir marker absent.
              #
              # The marker is /var/lib/wiki/mysql/mysql — the system schema
              # directory mariadb:11's initdb creates, and the engine-independent
              # one (aria_log_control and ibdata1 are Aria/InnoDB artifacts). The
              # tmpfiles rule above pre-creates /var/lib/wiki/mysql at every boot,
              # so its presence says nothing; only the inner directory does. An
              # image that reorganised the datadir layout would fire this on a
              # fresh install — a false alarm, never a false silence.
              #
              # "Was installed before" means the wiki/bookstack Secret exists,
              # because every activation that deploys the wiki writes it. That
              # record is deletable: step 2 of the SECRETS.md rotation deletes
              # this Secret, and until step 3 re-activates, the read below is
              # NotFound and the check stays silent.
              #
              # Only a NotFound naming this Secret is an answer. kubectl also
              # exits non-zero for a namespace that does not exist yet (the create
              # above runs under set +e) and for a transport error; latching on
              # either would silence the check for the rest of the run.
              if [ "$WIKI_DATADIR_CHECKED" = 0 ]; then
                if WIKI_SECRET_ERR="$($KCTL get secret bookstack -n wiki 2>&1 >/dev/null)"; then
                  WIKI_DATADIR_CHECKED=1
                  if [ ! -d /var/lib/wiki/mysql/mysql ]; then
                    echo "wiki: the wiki/bookstack Secret exists but the MariaDB datadir marker /var/lib/wiki/mysql/mysql is absent — a wiki was installed here before and its database is gone; the apply continues (the loss already happened), see the \"An empty database reads as healthy\" standing note in k8s/apps/wiki/RUNBOOK.md" >&2
                  fi
                else
                  case "$WIKI_SECRET_ERR" in
                    *'Error from server (NotFound): secrets "bookstack"'*) WIKI_DATADIR_CHECKED=1 ;;
                  esac
                fi
              fi
              # Divergence check: the nftables rule for 9100/10250 is scoped
              # to $CLUSTER_CIDR (k3s' default; the nix k3s module exposes no
              # cluster-cidr option). The node's podCIDR is a /24 slice of the
              # cluster-cidr, so it must fall INSIDE $CLUSTER_CIDR (not equal
              # it). A mismatch would silently break node-exporter/kubelet
              # scrapes, so fail the apply. Empty means the node isn't
              # registered yet — keep retrying.
              NODE_CIDR=$($KCTL get node -o jsonpath='{.items[0].spec.podCIDR}' 2>/dev/null || true)
              if [ -n "$NODE_CIDR" ] && ! cidr_contains "$CLUSTER_CIDR" "$NODE_CIDR"; then
                echo "error: node podCIDR $NODE_CIDR not within cluster-cidr $CLUSTER_CIDR (firewall rule mismatch)" >&2
                exit 1
              fi
              # PSS scoping (P2-36): the DCGM exporter needs root + SYS_ADMIN
              # (CDI GPU driver), so it gets a dedicated gpu/ namespace at PSS
              # privileged. monitoring/ must also be privileged: hostPath
              # volumes are forbidden at baseline — full stop, no read-only
              # exception — and this namespace runs two hostPath DaemonSets
              # by design (alloy tails /var/log/pods; kps node-exporter reads
              # /proc,/sys,/root). The original "baseline is enough" claim was
              # never true: it only looked true because every pod in the
              # namespace was grandfathered at create time, and the first
              # DaemonSet recreation proved it — alloy bounced and could not
              # come back until the label changed. grafana/prometheus/loki
              # pods themselves need nothing more than what privileged allows
              # them, so the namespace is privileged only because its
              # DaemonSets are. label --overwrite is idempotent, so an
              # existing namespace gets the label too.
              $KCTL label namespace gpu pod-security.kubernetes.io/enforce=privileged --overwrite
              $KCTL label namespace monitoring pod-security.kubernetes.io/enforce=privileged --overwrite
              # The wiki namespace is baseline, not privileged, and that is a
              # claim about the BookStack container rather than an aspiration:
              # it starts as root (s6-overlay cannot start any other way — as
              # uid 983 it dies with "unable to setgid to root"), and it needs
              # CHOWN, DAC_OVERRIDE, FOWNER, SETGID and SETUID, all five of
              # which are on baseline's allowed add-list, with
              # allowPrivilegeEscalation: false (verified against the image,
              # including with no_new_privs). See the header of
              # k8s/apps/wiki/templates/bookstack-deployment.yaml.
              $KCTL label namespace wiki pod-security.kubernetes.io/enforce=baseline --overwrite
              # The roborock namespace deliberately carries NO PSS enforce
              # label, same as the default namespace whose gateway pod uses
              # hostPort 8000: k3s 1.36's PodSecurity admission refuses
              # hostPort at BOTH restricted and baseline — even with
              # hostPort equal to containerPort, the upstream baseline
              # allowance this build does not implement:
              #   violates PodSecurity "baseline:latest": hostPort
              #   (container "server" uses hostPorts 555, 8881)
              # and hostPorts 555/8881 ARE this workload's whole ingestion
              # path. warn/audit stay at restricted so any future pod that
              # could run there announces itself. The container meets
              # restricted-grade settings everywhere else: explicit uid
              # (984), runAsNonRoot, seccomp, no SA token, drop ALL, no
              # privilege escalation, read-only root filesystem (all server
              # writes go to /data or /tmp) — see the header of
              # k8s/apps/roborock/templates/deployment.yaml. What bounds the
              # pod beyond that is the NetworkPolicy and the UniFi firewall
              # policies it mirrors. Removing an enforce label an older
              # deploy set keeps the namespace honest after this change.
              $KCTL label namespace roborock \
                  pod-security.kubernetes.io/warn=restricted \
                  pod-security.kubernetes.io/audit=restricted --overwrite
              $KCTL label namespace roborock pod-security.kubernetes.io/enforce- >/dev/null 2>&1 || true
              # forecats is `restricted`, and the volumes above exist so that is
              # achievable: `restricted` refuses a hostPath volume outright and
              # allows a PVC. A namespace no policy selects is DEFAULT ALLOW, so
              # this label is the enforcement rather than the intent.
              $KCTL label namespace ${forecatsNamespace} pod-security.kubernetes.io/enforce=restricted --overwrite
              # cert-manager is `restricted`, and that is a measurement rather
              # than an aspiration: all three Deployments in the vendored
              # v1.22.0 manifest set runAsNonRoot, the RuntimeDefault seccomp
              # profile, allowPrivilegeEscalation: false, drop ALL and a
              # read-only root filesystem, and none of them carries a hostPath,
              # hostPort or hostNetwork — the shapes that cost roborock its
              # enforce label. Enforcing means a future upgrade whose pod stops
              # meeting that is refused at admission instead of running; the
              # old ReplicaSet keeps serving until a human decides.
              $KCTL label namespace cert-manager pod-security.kubernetes.io/enforce=restricted --overwrite
              # Migration: older deploys applied three kubernetes-system
              # PrometheusRules (controller-manager/kube-proxy/scheduler) that
              # are now disabled in values. They carry no managed label, so
              # the prune below cannot see them; label them so the monitoring
              # pass prunes them. Once gone this is a silent no-op.
              for r in kps-kube-prometheus-stack-kubernetes-system-controller-manager \
                       kps-kube-prometheus-stack-kubernetes-system-kube-proxy \
                       kps-kube-prometheus-stack-kubernetes-system-scheduler; do
                $KCTL label prometheusrule -n monitoring "$r" "$MANAGED" \
                    "mjolnir/prune-group=monitoring" --overwrite >/dev/null 2>&1 || true
              done
              # kubelet SA + RBAC (system:node-reader) must exist before its
              # token is minted (k8s 1.24+ no longer auto-creates SA token
              # secrets). The SA is applied WITHOUT --prune (the monitoring pass
              # covers deletion) so a fresh install gets it before the token mint.
              # grafana admin creds as a proper K8s Secret (idempotent apply);
              # llm-api-key: the pod API key for llama.cpp /metrics auth;
              # litellm-metrics-key: the dedicated key for the gateway /metrics
              # scrape (both from the sops secrets above).
              # Fresh-install detection: the operator needs a restart only if
              # any CRD was missing before this apply (see above).
              CRDS_NEW=0
              for f in "$KPS_CRDS"/*; do
                $KCTL get crd "$($YQ -r '.metadata.name' "$f")" >/dev/null 2>&1 || CRDS_NEW=1
              done
              # Grafana dashboards: the sidecar picks up any ConfigMap in this
              # namespace labelled grafana_dashboard (labelValue empty = any).
              # litellm-keys (default ns): master key + postgres password + the
              # full DATABASE_URL (password embedded). The gateway pod reads
              # database-url + master-key; the postgres pod reads postgres-password.
              # Secret values go to 0600 files + --from-file so they never
              # appear in kubectl's argv (visible via ps / /proc/*/cmdline
              # during activation). printf '%s' matches --from-literal's
              # exact-value semantics (no trailing newline).
              ( umask 077
                printf '%s' "$LITELLM_MASTER" > "$T/secret-master-key"
                printf '%s' "$PG_PASSWORD" > "$T/secret-pg-password"
                printf '%s' "$LITELLM_DB_URL" > "$T/secret-db-url"
                printf '%s' "$POD_API_KEY" > "$T/secret-pod-api-key"
                printf '%s' "$GRAFANA_PW" > "$T/secret-grafana-pw"
                printf '%s' "$METRICS_KEY" > "$T/secret-metrics-key"
                printf '%s' "$CERT_MANAGER_CF_TOKEN" > "$T/secret-cf-token"
            ${wikiSecretFiles}
              )
              $KCTL apply -f "$T/monitoring-kubelet-sa.json" \
                && $KCTL create token kubelet-monitoring --namespace monitoring \
                    --duration="$TOKEN_DURATION" > "$T/kubelet-token" \
                && $KCTL create secret generic kubelet-monitoring-token \
                    --namespace monitoring \
                    --from-file=token="$T/kubelet-token" \
                    --dry-run=client -o yaml | label_all monitoring "true" > "$T/monitoring-kubelet-token.json" \
                && {
                      # The kube-reader credential is its own segment: its SA
                      # apply, its mint and its kubeconfig render are all
                      # best-effort, and nothing behind them in this chain reads
                      # their output — the kubelet-monitoring-token Secret above
                      # is the only minted token a Secret consumes.
                      #
                      # The mint re-runs on every activation, and so does the
                      # render — re-rendering keeps the file pointing at a token
                      # this run minted; it is not rotation, because a previous
                      # token stays valid until its expiry or ServiceAccount
                      # deletion. The lever that invalidates every token minted
                      # from the SA is deleting the ServiceAccount (or its
                      # ClusterRoleBinding).
                      #
                      # The SA is applied WITHOUT --prune here as well (the
                      # kube-system pass owns its deletion) so a fresh install
                      # has it before the mint.
                      KUBE_READER_DEST="/etc/rancher/k3s/k3s-readonly.yaml"
                      if [ "$KUBE_READER_MINTED" = 0 ]; then
                        if $KCTL apply -f "$T/kube-system-kube-reader-sa.json" \
                          && $KCTL create token kube-reader --namespace kube-system \
                              --duration="$TOKEN_DURATION" > "$T/kube-reader-token"; then
                          KUBE_READER_MINTED=1
                          # Server and CA are read out of the admin kubeconfig
                          # instead of written here: both move when the node's
                          # address or the cluster CA changes, and that file is the
                          # only thing that follows them. The CA goes in as data
                          # rather than by path because /var/lib/rancher is not
                          # readable by the user this file exists for.
                          #
                          # The render is a subshell behind an `if`: every fallible
                          # command in it carries its own `exit 1` guard, and the
                          # subshell is what keeps those exits from reaching the
                          # script — an exit that reached the script would cost the
                          # Secrets, the dashboards and every apply pass behind it
                          # for a host-local reason (an unreadable k3s.yaml, a group
                          # this host does not have). The gate then discards the
                          # subshell's status the way the wiki rotation gate does:
                          # the reason is in the journal, and the rest of the
                          # generation lands.
                          if (
                            umask 077
                            KUBE_READER_ADMIN="/etc/rancher/k3s/k3s.yaml"
                            # `// empty` and not a bare key: yq answers a missing key
                            # with the four letters "null", which is a non-empty
                            # string, so the guard below would read it as a CA and
                            # render `certificate-authority-data: null`.
                            KUBE_READER_SERVER="$("$YQ" -r '.clusters[0].cluster.server // empty' "$KUBE_READER_ADMIN")"
                            KUBE_READER_CA="$("$YQ" -r '.clusters[0].cluster."certificate-authority-data" // empty' "$KUBE_READER_ADMIN")"
                            [ -n "$KUBE_READER_SERVER" ] && [ -n "$KUBE_READER_CA" ] || {
                              echo "error: $KUBE_READER_ADMIN carries no cluster server or no certificate-authority-data" >&2
                              exit 1
                            }
                            KUBE_READER_TOKEN="$(cat "$T/kube-reader-token")"
                            [ -n "$KUBE_READER_TOKEN" ] || { echo "error: the kube-reader token mint produced an empty token" >&2; exit 1; }
                            # printf, a shell builtin, and not `yq --arg`: a value in a
                            # command's argv is readable from /proc/*/cmdline for the
                            # length of the activation.
                            # A temp beside the destination and not in $T: mv across
                            # filesystems is a copy, and a copy is what leaves the
                            # destination half-written.
                            KUBE_READER_TMP="$(mktemp "$KUBE_READER_DEST.XXXXXX")" \
                              || { echo "error: no temporary kubeconfig could be created beside $KUBE_READER_DEST" >&2; exit 1; }
                            # Nothing but this trap reaps the temp: it lives beside
                            # the destination, outside $T, and from here on it holds
                            # a live token — a render that exits before the mv would
                            # otherwise leave one behind per activation.
                            trap 'rm -f "$KUBE_READER_TMP"' EXIT
                            printf '%s\n' \
                              'apiVersion: v1' \
                              'kind: Config' \
                              'clusters:' \
                              '- name: default' \
                              '  cluster:' \
                              "    server: $KUBE_READER_SERVER" \
                              "    certificate-authority-data: $KUBE_READER_CA" \
                              'contexts:' \
                              '- name: default' \
                              '  context:' \
                              '    cluster: default' \
                              '    user: kube-reader' \
                              'current-context: default' \
                              'users:' \
                              '- name: kube-reader' \
                              '  user:' \
                              "    token: $KUBE_READER_TOKEN" \
                              > "$KUBE_READER_TMP"
                            [ -s "$KUBE_READER_TMP" ] || { echo "error: the kubeconfig render left $KUBE_READER_TMP empty" >&2; exit 1; }
                            # root:mestruble 0640: k3s.yaml is root:root 0600 behind
                            # a sudo password, so a root:root file is unreadable by
                            # the very user it exists for. The group is declared with
                            # its membership in nix/users/mestruble.nix and named
                            # here through it — the user's own group is "users",
                            # which would hand the file to every normal user.
                            # --write-kubeconfig-mode and --write-kubeconfig-group
                            # were rejected: they hand out the admin credential, not
                            # a read-only one.
                            chown "root:${config.users.groups.mestruble.name}" "$KUBE_READER_TMP" \
                              && chmod 0640 "$KUBE_READER_TMP" \
                              && mv -f "$KUBE_READER_TMP" "$KUBE_READER_DEST" \
                              || { echo "error: $KUBE_READER_DEST was not installed (see above)" >&2; exit 1; }
                          ); then
                            echo "kube-reader: /etc/rancher/k3s/k3s-readonly.yaml refreshed from a token minted by this run" >&2
                          else
                            echo "kube-reader: error: the read-only kubeconfig was not rendered (the reason is above); $KUBE_READER_DEST keeps whatever it held before, and the rest of the activation continues" >&2
                          fi
                        else
                          echo "kube-reader: error: the ServiceAccount apply or the token mint failed (the reason is above); no credential is refreshed, and the rest of the activation continues" >&2
                        fi
                      fi
                    } \
                && $KCTL create secret generic litellm-keys \
                    --namespace default \
                    --from-file=master-key="$T/secret-master-key" \
                    --from-file=postgres-password="$T/secret-pg-password" \
                    --from-file=database-url="$T/secret-db-url" \
                    --from-file=pod-api-key="$T/secret-pod-api-key" \
                    --dry-run=client -o yaml | label_all default "true" > "$T/default-litellm-keys.json" \
                && $KCTL create secret generic monitoring-secrets \
                    --namespace monitoring \
                    --from-literal=admin-user=admin \
                    --from-file=admin-password="$T/secret-grafana-pw" \
                    --dry-run=client -o yaml | label_all monitoring "true" > "$T/monitoring-secrets.json" \
                && $KCTL create secret generic llm-api-key \
                    --namespace monitoring \
                    --from-file=token="$T/secret-pod-api-key" \
                    --dry-run=client -o yaml | label_all monitoring "true" > "$T/monitoring-llm-api-key.json" \
                && $KCTL create secret generic litellm-metrics-key \
                    --namespace monitoring \
                    --from-file=token="$T/secret-metrics-key" \
                    --dry-run=client -o yaml | label_all monitoring "true" > "$T/monitoring-litellm-metrics-key.json" \
                && {
                      # An empty token must not replace the credential cert-manager's live
                      # solver is using (the skip is judged at the token read).
                      if [ -n "$CERT_MANAGER_CF_TOKEN" ]; then
                        $KCTL create secret generic cloudflare-api-token \
                          --namespace cert-manager \
                          --from-file=api-token="$T/secret-cf-token" \
                          --dry-run=client -o yaml | label_all cert-manager "true" > "$T/cert-manager-cf-token.json"
                      fi
                    } \
                && $KCTL create configmap mjolnir-dashboards \
                    --namespace monitoring \
                    --from-file=cluster-overview.json=${k8sDir}/apps/monitoring/dashboards/cluster-overview.json \
                    --from-file=llm-fleet.json=${k8sDir}/apps/monitoring/dashboards/llm-fleet.json \
                    --from-file=llm-overview.json=${k8sDir}/apps/monitoring/dashboards/llm-overview.json \
                    --from-file=on-demand-fleet.json=${k8sDir}/apps/monitoring/dashboards/on-demand-fleet.json \
                    --dry-run=client -o yaml | label_all monitoring "true" > "$T/monitoring-dashboards.json" \
                && cat "$T/monitoring-static.json" "$T/monitoring-kubelet-token.json" \
                    "$T/monitoring-secrets.json" "$T/monitoring-llm-api-key.json" \
                    "$T/monitoring-litellm-metrics-key.json" \
                    "$T/monitoring-dashboards.json" > "$T/monitoring.yaml" \
                && cat "$T/default-ai.json" "$T/default-litellm-keys.json" > "$T/default.yaml" \
                && {
                      if [ -n "$CERT_MANAGER_CF_TOKEN" ]; then
                        cat "$T/cert-manager-netpol.json" "$T/cert-manager.json" "$T/cert-manager-wildcard-sm.json" "$T/cert-manager-cf-token.json" > "$T/cert-manager-final.json"
                      fi
                    } \
                && $KCTL apply --server-side --force-conflicts -f "$T/crds.json" \
                && $KCTL apply --server-side --force-conflicts -f "$T/cert-manager-crds.json" \
                && apply_pruned "$SEL_CLUSTER" "" "$T/cluster.yaml" \
                && apply_pruned "$SEL_DEFAULT" "${modelNamespace}" "$T/default.yaml" \
                && apply_pruned "$SEL_MONITORING" "monitoring" "$T/monitoring.yaml" \
                && apply_pruned "$SEL_GPU" "gpu" "$T/gpu-charts.json" \
                && apply_pruned "$SEL_KUBE_SYSTEM" "kube-system" "$T/kube-system.yaml" \
                && {
                      # An empty token leaves this bundle carrying no cloudflare-api-token at
                      # all, and core/v1/Secret is in PRUNE_ALLOWLIST, so the pass would prune
                      # the credential cert-manager is using today: the pass does not run, and
                      # the namespace keeps its previous state until the next activation.
                      if [ -n "$CERT_MANAGER_CF_TOKEN" ]; then
                        apply_pruned "$SEL_CERT_MANAGER" "cert-manager" "$T/cert-manager-final.json"
                      else
                        echo "cert-manager: the pass is skipped for the reason named at the token read; cert-manager keeps its previous state and the rest of the activation continues" >&2
                      fi
                    } \
                && {
                      # The forecats pass is the second pass whose failure does
                      # not abort the activation, and unlike wiki it sits in the
                      # middle of this chain: as a bare `apply_pruned` its status
                      # decided every pass after it — the dashboards label, the
                      # metrics-key registration, the wiki pass — and the retry
                      # loop then re-ran the whole script for five minutes before
                      # the unit went red. A household value that decrypts empty
                      # is a forecats fact alone: it names a Secret no other
                      # namespace reads.
                      #
                      # Skipped whole, never applied half. core/v1/Secret and
                      # core/v1/PersistentVolumeClaim are both in
                      # PRUNE_ALLOWLIST, so a pass carrying the claims without
                      # the Secret (or the reverse) prunes whatever the cluster
                      # already holds, with a green unit. Either the document is
                      # complete or the pass does not run, and the namespace
                      # keeps its previous state until the next activation.
                      if [ "$FORECATS_DEPLOY" != "1" ]; then
                        echo "forecats: the pass is skipped for the reason named above; forecats stays at its previous state and every other namespace still applies" >&2
                      elif ! apply_pruned "$SEL_FORECATS" "${forecatsNamespace}" "$T/forecats.json"; then
                        echo "forecats: error: forecats apply pass failed (see output above); forecats stays at its previous state and the rest of the activation continues" >&2
                      fi
                    } \
                && $KCTL label configmap mjolnir-dashboards --namespace monitoring grafana_dashboard=1 --overwrite \
                && register_metrics_key \
                && {
                      # The wiki pass runs last and it is the second apply pass
                      # whose failure does NOT abort the activation (forecats is
                      # the other, earlier in this chain): a broken optional
                      # service must not cost the monitoring stack that
                      # sits behind it in the chain. Every wiki failure — the
                      # rotation guard below included — is loud in the journal,
                      # lets the rest of the generation land, and leaves the
                      # unit green. Nor is it retried: the realistic wiki
                      # failure is not transient — raising persistence.size
                      # (k8s/apps/wiki/templates/pvc.yaml) makes the existing
                      # claim mismatch its own immutable spec, and kubectl
                      # answers "field is immutable", which no retry fixes.
                      if [ "$WIKI_DEPLOY" = "1" ]; then
                        # DB_PASSWORD rotation guard. The cluster's own
                        # wiki/bookstack Secret is the only record of the value
                        # last applied, so the comparison is against that and not
                        # against sops. Proceed on a match, on no Secret yet (a
                        # fresh install), or on a get that itself fails: the guard
                        # is skipped then, accepted because an API server
                        # unreachable enough to fail this read fails the apply
                        # chain below too, and that reports itself.
                        #
                        # Refuse without failing the generation: exiting 1 makes
                        # deploy-rs roll the whole system generation back while
                        # the five apply passes that already landed stay in the
                        # cluster, and the two states then diverge until a human
                        # notices. WIKI_ROTATE_OK=0 gates the apply chain below.
                        # Why the password cannot be rotated by editing sops, and
                        # the one-sitting procedure that can: k8s/apps/wiki/SECRETS.md.
                        WIKI_ROTATE_OK=1
                        if APPLIED_DB_B64="$($KCTL get secret bookstack -n wiki -o jsonpath='{.data.DB_PASSWORD}' 2>/dev/null)"; then
                          APPLIED_DB_PASSWORD="$(printf '%s' "$APPLIED_DB_B64" | base64 -d 2>/dev/null)"
                          if [ -n "$APPLIED_DB_PASSWORD" ] && [ "$APPLIED_DB_PASSWORD" != "$WIKI_DB_PASSWORD" ]; then
                            WIKI_ROTATE_OK=0
                            echo "wiki: rotation refused — the wiki pass is skipped; the unit stays green" >&2
                            echo "error: wiki db-password rotation refused: services/wiki/db-password no longer matches the DB_PASSWORD last applied to the wiki/bookstack Secret, and this stack cannot rotate it. The MariaDB image sets the bookstack account's password only while the data directory is empty, so applying the new value would update the Secret and BookStack's environment while the database account keeps the old password; the mismatch would surface as Access denied at the next BookStack start. The Secret is NOT updated and the wiki stays at its previous, consistent state." >&2
                            echo "error: to change the password anyway (in one sitting — BookStack's live connections break at step 1): (1) k3s kubectl exec -it -n wiki deploy/wiki-mariadb -- mariadb -u bookstack -p  (old password at the prompt, so it stays out of any argv), then SET PASSWORD = '<the new password>';  (2) k3s kubectl delete secret bookstack -n wiki  — that Secret is this guard's memory of the last applied value;  (3) re-activate, which recreates the Secret from sops;  (4) k3s kubectl rollout restart deploy/wiki-bookstack -n wiki. Reasoning and the full version of these steps: k8s/apps/wiki/SECRETS.md." >&2
                          fi
                        fi
                        # traefik terminates TLS at the LAN Ingress, so the
                        # certificate must be for the host being served: host
                        # and Secret name are read out of the render rather than
                        # repeated here, so values.yaml stays the only place
                        # they are written. Self-signed and regenerated every
                        # pass — that keeps the Secret inside this pass's prune
                        # scope, so it is never orphaned; cert-manager and a
                        # real certificate belong to the canonical-URLs phase.
                        # head -1 means only the first Ingress gets a
                        # certificate: a second one's tls secretName would be
                        # pruned like any Secret the apply does not carry.
                        : > "$T/wiki-tls.json"
                        # From the printf'd 0600 files, never the sops paths:
                        # OIDC_CLIENT_SECRET must byte-match the value
                        # registered in Pocket ID, newline for newline.
                        #
                        # The whole pass is one guard: core/v1/Secret is in
                        # PRUNE_ALLOWLIST and both Secrets carry the wiki
                        # selector, so an apply whose Secret document is missing
                        # would prune the live Secrets while the activation
                        # exits 0 — and the rotation guard above would lose its
                        # record of the last applied value. Under set +e a bare
                        # assignment discards yq's status, and a render whose
                        # shape yq cannot read would answer "no Ingress"; hence
                        # the extractions are spliced into the chain and an empty
                        # or half-populated document is a failure in its own
                        # right.
                        #
                        # A transient openssl failure therefore applies nothing in
                        # this pass, with no red unit and no retry — the pass sits
                        # in the && chain that ends in exit 0, so the retry loop is
                        # short-circuited — and the wiki stays where it was until
                        # the next activation.
                        # The refusal gate wraps the whole pass: `if <false>; then
                        # ...; fi` yields status 0, so a refusal leaves the enclosing
                        # && chain unbroken and the unit still exits 0.
                        if [ "$WIKI_ROTATE_OK" = "1" ]; then
                          if ! {
                            WIKI_TLS_HOST="$($YQ -r 'select(.kind == "Ingress") | .spec.tls[0].hosts[0] // empty' "$T/wiki-chart.json" | head -1)" \
                            && WIKI_TLS_SECRET="$($YQ -r 'select(.kind == "Ingress") | .spec.tls[0].secretName // empty' "$T/wiki-chart.json" | head -1)" \
                            && {
                               # The disabled-Ingress path has to end in status
                               # 0 (the echo): this if is spliced into the &&
                               # chain, so a false test here fails the pass.
                               if [ -n "$WIKI_TLS_HOST" ] && [ -n "$WIKI_TLS_SECRET" ]; then
                                 $OPENSSL req -x509 -newkey rsa:2048 -nodes \
                                     -keyout "$T/wiki-tls.key" \
                                     -out "$T/wiki-tls.crt" \
                                     -days 3650 \
                                     -subj "/CN=$WIKI_TLS_HOST" \
                                     -addext "subjectAltName=DNS:$WIKI_TLS_HOST" \
                                   && $KCTL create secret tls "$WIKI_TLS_SECRET" \
                                       --namespace wiki \
                                       --cert="$T/wiki-tls.crt" \
                                       --key="$T/wiki-tls.key" \
                                       --dry-run=client -o yaml | label_all wiki "true" > "$T/wiki-tls.json" \
                                   && nonempty "$T/wiki-tls.json" "create secret tls"
                               else
                                 [ -z "$WIKI_TLS_HOST" ] && [ -z "$WIKI_TLS_SECRET" ] && \
                                   echo "note: ingress disabled — the wiki-tls Secret is outside this apply and will be pruned"
                               fi
                             } \
                            && $KCTL create secret generic bookstack \
                                --namespace wiki${wikiSecretFromArgs} \
                                --dry-run=client -o yaml | label_all wiki "true" > "$T/wiki-secret.json" \
                            && nonempty "$T/wiki-secret.json" "create secret generic" \
                            && cat "$T/wiki-secret.json" "$T/wiki-tls.json" "$T/wiki-chart.json" > "$T/wiki.yaml" \
                            && apply_pruned "$SEL_WIKI" "wiki" "$T/wiki.yaml"
                          }; then
                            echo "wiki: error: wiki apply pass failed (see output above); the wiki stays at its previous state and the rest of the activation continues" >&2
                          fi
                        fi
                      else
                        if [ -n "$WIKI_SKIP_REASON" ]; then
                          echo "wiki: $WIKI_SKIP_REASON" >&2
                        else
                          echo "wiki: wiki pass skipped (no reason recorded)" >&2
                        fi
                      fi
                    } \
                && { if [ "$ROBOROCK_DEPLOY" = "1" ]; then
                  if ! {
                    # Assemble config.toml from the skeleton + sops values.
                    # -no-unset -no-empty turn a stray placeholder in the
                    # skeleton (including one that names an ambient variable —
                    # TELEGRAM_BOT_TOKEN is exported here) into a hard failure
                    # instead of a silently empty or leak-filled value; the
                    # values themselves (pbkdf2 hashes, base64 session
                    # secret) are inserted verbatim. 0600 files: the config
                    # carries the password hashes and the token; nothing
                    # reaches kubectl's argv.
                    #
                    # Annotating the rendered deployment afterwards needs a
                    # SINGLE-doc file: yq's in-place round-trip merges
                    # multi-doc YAML into one object (a failed patch that
                    # mixed the Secret's data into the Deployment proved it)
                    # and a bare select drops every non-matching document,
                    # so the Deployment is extracted to its own file, that
                    # one doc is annotated, and the rest is kept as-is.
                    ( umask 077
                      export ROBOROCK_ADMIN_PASSWORD_HASH ROBOROCK_SESSION_SECRET \
                             ROBOROCK_PROTOCOL_LOGIN_EMAIL ROBOROCK_PROTOCOL_PIN_HASH \
                             ROBOROCK_ACME_EMAIL
                      printf '%s' "$ROBOROCK_CLOUDFLARE_TOKEN" > "$T/roborock-cloudflare-token"
                      $ENVSUBST -no-unset -no-empty \
                          < ${roborockConfigSkeleton} > "$T/roborock-config.toml"
                      [ -s "$T/roborock-config.toml" ] || { echo "error: roborock config assembly produced an empty config.toml" >&2; exit 1; }
                      # The config's sha256 rides the pod template as an
                      # annotation (set outside this subshell, below): the
                      # config.toml mount is a subPath mount kubelet never
                      # updates, so a Secret change is invisible to the pod —
                      # the annotation change is what makes the apply's
                      # rollout restart the deployment, and a rotated value
                      # land.
                    ) \
                    && ROBOROCK_CHECKSUM="$(sha256sum "$T/roborock-config.toml" | cut -d' ' -f1)" \
                    && export ROBOROCK_CHECKSUM \
                    && $KCTL create secret generic roborock-config \
                        --namespace roborock \
                        --from-file=CONFIG_TOML="$T/roborock-config.toml" \
                        --from-file=CLOUDFLARE_TOKEN="$T/roborock-cloudflare-token" \
                        --dry-run=client -o yaml | label_all roborock "true" > "$T/roborock-secret.json" \
                    && nonempty "$T/roborock-secret.json" "create secret generic" \
                    && $YQ -y --explicit-start 'select(.kind == "Deployment")' "$T/roborock-chart.json" > "$T/roborock-deploy.yaml" \
                    && $YQ -y --explicit-start 'select(.kind != "Deployment")' "$T/roborock-chart.json" > "$T/roborock-rest.yaml" \
                    && $YQ -yi --explicit-start '.spec.template.metadata.annotations = ((.spec.template.metadata.annotations // {}) + {"roborock/secret-checksum": env.ROBOROCK_CHECKSUM})' "$T/roborock-deploy.yaml" \
                    && cat "$T/roborock-secret.json" "$T/roborock-rest.yaml" "$T/roborock-deploy.yaml" > "$T/roborock.yaml" \
                    && {
                      # The assembly guard. yq's YAML output separates
                      # documents with --- between them but not before the
                      # first, and -yi's rewrite drops even that, so the three
                      # yq calls above emit with --explicit-start and every
                      # document carries its own boundary into the cat. A
                      # boundary lost anywhere merges two documents into one
                      # (YAML resolves duplicate keys to the last occurrence):
                      # the bundle parses as fewer documents than its parts
                      # carry between them while every part still looks fine
                      # alone. The expected count is the parts' sum, not a
                      # literal, so a chart that grows a template moves both
                      # sides. The message names counts and not documents: the
                      # bundle carries the roborock-config Secret and the
                      # journal is readable by unprivileged local users. A
                      # green run claims the bundle parsed as many documents
                      # as its parts carry; it does not claim each is the one
                      # its part named, nor that any of them is valid.
                      roborock_got="$($YQ -r 'select(.apiVersion != null) | .kind' "$T/roborock.yaml" | wc -l)"
                      roborock_want=$(( $("$YQ" -r 'select(.apiVersion != null) | .kind' "$T/roborock-secret.json" | wc -l) + $("$YQ" -r 'select(.apiVersion != null) | .kind' "$T/roborock-chart.json" | wc -l) ))
                      [ "$roborock_got" = "$roborock_want" ] || {
                        echo "roborock: error: the assembled roborock.yaml carries $roborock_got documents; its parts carry $roborock_want between them — a document boundary was lost in assembly, and the bundle is not applied" >&2
                        false
                      }
                    } \
                    && apply_pruned "$SEL_ROBOROCK" "roborock" "$T/roborock.yaml"
                  }; then
                    echo "roborock: error: roborock apply pass failed (see output above); the server stays at its previous state and the rest of the activation continues" >&2
                  fi
                else
                  if [ -n "$ROBOROCK_SKIP_REASON" ]; then
                    echo "roborock: $ROBOROCK_SKIP_REASON" >&2
                  else
                    echo "roborock: roborock pass skipped (no reason recorded)" >&2
                  fi
                fi } \
                && {
                      # The gate: both webhook configurations ship with
                      # failurePolicy: Fail and no caBundle, and the cainjector —
                      # a separate Deployment from the controller — fills the
                      # bundle from cert-manager/cert-manager-webhook-ca at
                      # runtime, so a create before injection is rejected by the
                      # validating webhook (cert-manager.io */*, CREATE/UPDATE).
                      # The caBundles gate rather than the controller's Ready
                      # because Ready says nothing about whether the cainjector
                      # has run; both are checked because the mutating webhook
                      # intercepts the CertificateRequests the controller mints
                      # for the Certificate.
                      #
                      # Last among the apply passes: a false here skips only what
                      # follows — the CRD-change rollout restart and the exit — so
                      # a cainjector that never injects costs the wildcard cert and
                      # the operator restart, but no apply pass. Spliced any earlier,
                      # the same false would skip the passes above it too.
                      #
                      # Fatal, not wrapped the way forecats and wiki are: the
                      # retry loop around this chain is what waits for the
                      # first injection, and a gate returning 0 would let
                      # iteration 1 reach `exit 0` with the cert never applied.
                      # caBundle is a field of WebhookClientConfig, not of the
                      # webhook entry: .webhooks[0].caBundle reads empty forever,
                      # and a patch to that path is rejected with "unknown field".
                      CM_MUT_CA="$($KCTL get mutatingwebhookconfiguration cert-manager-webhook -o jsonpath='{.webhooks[0].clientConfig.caBundle}' 2>/dev/null || true)"
                      CM_VAL_CA="$($KCTL get validatingwebhookconfiguration cert-manager-webhook -o jsonpath='{.webhooks[0].clientConfig.caBundle}' 2>/dev/null || true)"
                      # An empty token skips the objects passes too: the cert-manager
                      # pass above did not run, so where cert-manager is not installed
                      # the caBundles are never injected, and waiting here would retry
                      # the whole chain to the failed exit below.
                      if [ -z "$CERT_MANAGER_CF_TOKEN" ]; then
                        echo "cert-manager: the wildcard cert objects passes are skipped along with the cert-manager pass for the reason named at the token read; the rest of the activation continues" >&2
                      elif [ -n "$CM_MUT_CA" ] && [ -n "$CM_VAL_CA" ]; then
                        # Each prune pass's selector matches only that pass's
                        # kinds — one group per split above — so neither pass
                        # can delete the other's object.
                        apply_pruned "$SEL_CERT_MANAGER_OBJECTS_CLUSTER" "" "$T/cert-manager-objects-cluster.json" \
                          && apply_pruned "$SEL_CERT_MANAGER_OBJECTS_KUBE_SYSTEM" "kube-system" "$T/cert-manager-objects-kube-system.json"
                      else
                        echo "cert-manager: waiting for the webhook caBundles to be injected (mutating caBundle: ''${#CM_MUT_CA} bytes, validating: ''${#CM_VAL_CA} bytes; the apply chain retries)" >&2
                        false
                      fi
                    } \
                && { if [ "$CRDS_NEW" -eq 1 ]; then
                    $KCTL rollout restart deploy/kps-kube-prometheus-stack-operator --namespace monitoring
                  fi
                  exit 0
                }
              sleep 2
            done
            echo "error: chart apply failed after 5min" >&2
            exit 1
          '';
        };

        # 6443: k3s API server. 9100: node-exporter, 10250: kubelet — both
        # are hostNetwork on the node and scraped by Prometheus from the pod
        # network, so the INPUT chain must let the pod CIDR reach them.
        # allowedTCPPorts has no source restriction, so 9100/10250 get an
        # explicit nftables rule scoped to the pod CIDR (clusterCidr above;
        # the activation script fails the apply if the running cluster
        # diverges from it) instead.
        networking.firewall.allowedTCPPorts = lib.mkIf (cfg.role == "server") [ 6443 ];
        # extraInputRules is appended to the input-allow chain (nftables
        # backend; extraCommands is iptables-only and asserts here). The VXLAN
        # allow is what flannel needs the moment a second node joins: without
        # it, roque's pods are unreachable from here and mjolnir's from there,
        # and the failure is a routing timeout, not a firewall log.
        networking.firewall.extraInputRules =
          lib.mkIf (cfg.role == "server") ''
            tcp dport { 9100, 10250 } ip saddr ${clusterCidr} accept
            udp dport 8472 ip saddr ${roqueLanIp} accept
          '';
        # NOTE: the LiteLLM gateway's hostPort 8000 is NOT covered by the
        # firewall above — hostPort traffic is DNAT'd via PREROUTING to the
        # pod CNI interface and never traverses the INPUT chain that
        # networking.firewall controls. The pods themselves are ClusterIP-only
        # and authenticate with the LLAMA_API_KEY env var (from the
        # litellm-keys Secret).
      };
    };

  # `envFrom` copies the Secret's keys verbatim into the render pod's
  # environment and the pipeline looks `FORECATS_CALENDAR_FEEDS` up by name, so
  # the key in the Secret is the whole contract between the two — and nothing
  # downstream compares them: a Secret carrying a different key starts a pod
  # that has no calendar and says nothing until the run refuses.
  #
  # Both documents this reads are generated from `forecatsSecret.keys`, so it
  # holds no list of its own. What it pins is the two things generation cannot
  # assert: that the generated key is the name the pipeline reads, and that the
  # substitution the activation script performs — same envsubst, same flags —
  # fills every placeholder of the document it is given. A placeholder named for
  # a different variable than the key beside it therefore fails the build here
  # rather than applying a Secret whose value is the text of its own placeholder.
  perSystem =
    { pkgs, ... }:
    {
      checks.forecats-secret-keys = pkgs.runCommand "forecats-secret-keys-check" {
        secretManifest = builtins.toFile "forecats-secret.yaml" forecatsSecretText;
        chartValues = builtins.toFile "forecats-chart-values.yaml" inputs.self.nixosConfigurations.mjolnir.config.services.k3s.appChartValues.forecats;
        chartTemplates = ../../k8s + "/apps/forecats/templates";
        pipelineSource = ../../src/forecats-pipeline;
      } ''
        set -eu
        YQ="${pkgs.yq}/bin/yq"
        JQ="${pkgs.jq}/bin/jq"
        ENVSUBST="${pkgs.envsubst}/bin/envsubst"

        secretKeys="$($YQ -c '.data // {} | keys | sort' "$secretManifest")"
        chartKeys="$($YQ -c '.secret.keys | sort' "$chartValues")"
        [ "$secretKeys" = "$chartKeys" ] || { \
          echo "error: the forecats Secret and the keys the chart is told to read disagree" >&2; \
          echo "  Secret  ($secretManifest): $secretKeys" >&2; \
          echo "  chart   ($chartValues): $chartKeys" >&2; \
          echo "both are generated from forecatsSecret.keys in nix/services/k3s.nix; a key added to one interpolation and not the other is the bug." >&2; \
          exit 1; }

        # The name the pipeline reads. `envFrom` gives the pod no way to rename
        # a key, so this is the whole contract between the Secret and
        # forecats_pipeline.pipeline.
        echo "$chartKeys" | $JQ -e 'index("FORECATS_CALENDAR_FEEDS") != null' >/dev/null || { \
          echo "error: the forecats Secret does not carry FORECATS_CALENDAR_FEEDS, the variable forecats_pipeline.pipeline refuses a nightly run without" >&2; \
          exit 1; }

        secretName="$($YQ -r '.metadata.name' "$secretManifest")"
        chartSecretName="$($YQ -r '.secret.name' "$chartValues")"
        [ "$secretName" = "$chartSecretName" ] || { \
          echo "error: the forecats Secret is created as '$secretName' and the chart reads '$chartSecretName'" >&2; \
          exit 1; }

        # The activation script's substitution, run here. -no-unset refuses a
        # placeholder with no variable behind it, so every placeholder must be
        # named for the key it sits beside; the comparison after it catches a
        # value that moved when nothing should have moved.
        for key in $(echo "$secretKeys" | $JQ -r '.[]'); do
          export "''${key}_B64=substituted"
        done
        $ENVSUBST -no-unset -no-empty < "$secretManifest" > "$out"
        $YQ -e '(.data | to_entries | map(select(.value != "substituted")) | length) == 0' "$out" >/dev/null || { \
          echo "error: substituting the forecats Secret moved a value that is not its own <key>_B64 placeholder" >&2; \
          exit 1; }

        # Every key the deploy decrypts is named, by the chart that turns it into a
        # flag or by the pipeline that looks it up in its own environment. A key
        # nothing reads is still decrypted during activation, before the apply
        # oneshot runs and with no pass left to skip — which is how three unread
        # keys got as far as stopping the namespaces that do not read them. The
        # list this loops over is generated, so a key added to forecatsSecret.keys
        # and consumed by nobody fails here.
        for key in $(echo "$secretKeys" | $JQ -r '.[]'); do
          if ! grep -rq -- "$key" "$chartTemplates" "$pipelineSource"; then
            echo "error: $key is a key of the forecats Secret and neither k8s/apps/forecats/templates nor src/forecats-pipeline names it" >&2
            echo "  a key that stops being consumed belongs off forecatsSecret.keys, not on it." >&2
            exit 1
          fi
        done
      '';

    # --prune-allowlist replaces rather than extends kubectl's default allowlist,
    # so a Kind no entry names is never pruned by any pass. This reads the
    # (apiVersion, Kind) pairs under k8s/manifests/ — .yaml and .yml at any
    # depth, the items of a kind: List included, the shape label_all labels —
    # rather than a second list of the groups they are supposed to be, and
    # asserts both directions: every pair has an entry matching
    # group/version/Kind exactly, and every entry whose Kind a pair carries
    # matches one it writes. An entry that is not exactly three non-empty
    # slash-separated segments fails the build instead of matching nothing. A
    # green run claims nothing about kinds only charts render.
    checks.prune-allowlist-api-groups = pkgs.runCommand "prune-allowlist-api-groups-check" {
      manifests = k8sDir + "/manifests";
      allowlist = builtins.toFile "prune-allowlist.txt" (lib.concatStringsSep "\n" pruneAllowlist);
    } ''
      set -eu
      YQ="${pkgs.yq}/bin/yq"
      JQ="${pkgs.jq}/bin/jq"

      pairs="$(find "$manifests" -type f \( -name '*.yaml' -o -name '*.yml' \) -print0 |
        xargs -0 -r "$YQ" -r '
          select(.apiVersion != null and .kind != null)
          | if .kind == "List"
            then .items[]? | select(.apiVersion != null and .kind != null) | .apiVersion + " " + .kind
            else .apiVersion + " " + .kind
            end')"
      [ -n "$pairs" ] || { echo "error: no YAML manifests found under $manifests" >&2; exit 1; }

      # "v1" and "core/v1" name one group; the allowlist spells the core group
      # out, so both are normalised to it before they are compared.
      $JQ -rn --arg pairs "$pairs" --rawfile allowlist "$allowlist" '
        ($pairs | split("\n") | map(select(length > 0))
          | map(split(" ") | { id: (.[0] | if contains("/") then . else "core/" + . end), kind: .[1] })
          | unique_by(.id + " " + .kind)) as $manifest
        | ($allowlist | split("\n") | map(select(length > 0) | split("/"))) as $allow
        | ($allow | map(select(length != 3 or any(.[]; length == 0)))) as $malformed
        | ($allow | map(select(length == 3 and all(.[]; length > 0)))) as $entries
        | ([ $entries[]
            | . as $entry
            | select(any($manifest[]; .kind == $entry[2]))
            | select(any($manifest[]; .kind == $entry[2] and .id == ($entry[0] + "/" + $entry[1])) | not)
            | $entry | join("/") ]) as $stale
        | ([ $manifest[]
            | . as $m
            | select(($entries | map(select((.[0] + "/" + .[1]) == $m.id and .[2] == $m.kind)) | length) == 0)
            | $m.id + "/" + $m.kind ]) as $unlisted
        | ([ (if ($malformed | length) > 0 then
                "PRUNE_ALLOWLIST entries that are not exactly group/version/Kind: "
                  + ($malformed | map(join("/")) | join(", "))
                  + " — kubectl matches an entry on exactly three non-empty slash-separated segments, so these match nothing"
              else empty end),
              (if ($stale | length) > 0 then
                "PRUNE_ALLOWLIST entries no manifest in k8s/manifests/ writes: " + ($stale | join(", "))
                  + " — kubectl matches an allowlist entry on group/version/Kind exactly, so these are never pruned"
              else empty end),
              (if ($unlisted | length) > 0 then
                "Kinds written under k8s/manifests/ that PRUNE_ALLOWLIST does not list: " + ($unlisted | join(", "))
                  + " — --prune-allowlist replaces rather than extends the default allowlist, so a Kind absent from the array is never pruned by any pass"
              else empty end) ]
          | select(length > 0)
          | error(join("\n")))
      ' > "$out"
    '';
    };
}
