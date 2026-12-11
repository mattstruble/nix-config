"""The renderer is the one stage with a GPU behind it, so it is the one with a fake."""

import errno
import os
import subprocess
from dataclasses import replace
from math import gcd
from pathlib import Path
from struct import Struct

import pytest
from conftest import REPORT_INBOX
from forecats_pipeline import render_stage
from forecats_pipeline.contracts import Caption, PipelineRefusal
from forecats_pipeline.render_stage import (
    BANNER,
    PANEL,
    RENDITIONS,
    REPORT_ADDRESS_ENV,
    FakeRenderer,
    Rendition,
    SdCliRenderer,
    SdCliSettings,
    TerminalRenderRefusal,
    draw_placeholder,
)

CAPTION = Caption(text="a rainy street", template_hash="abc", style="risograph")
CLI = "/nix/store/x/bin/sd-cli"


def png_size(path: Path) -> tuple[int, int]:
    body = path.read_bytes()
    assert body[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = Struct(">II").unpack(body[16:24])
    return width, height


class FakeProcesses:
    """Records the processes the renderer started, and answers them.

    The two streams are named for the `CompletedProcess` fields they fill,
    because which one a diagnostic arrives on is a fact about sd-cli.
    """

    def __init__(self, returncode: int = 0, stderr: str = "", stdout: str = "") -> None:
        self.calls: list[list[str]] = []
        self.environments: list[dict[str, str]] = []
        self._returncode = returncode
        self._stderr = stderr
        self._stdout = stdout

    def __call__(self, argv, *args, **kwargs) -> subprocess.CompletedProcess:
        command = list(argv)
        self.calls.append(command)
        self.environments.append(kwargs.get("env") or {})
        return subprocess.CompletedProcess(command, self._returncode, self._stdout, self._stderr)

    @property
    def started(self) -> list[str]:
        """The program of every process the render started, in order."""
        return [command[0] for command in self.calls]


class DrawingProcesses(FakeProcesses):
    """The CLI answered with a success and the picture it promised.

    A render that exits 0 having written nothing is refused, so a test that wants
    the returned `Rendered` has to hand over the file too.
    """

    def __call__(self, argv, *args, **kwargs) -> subprocess.CompletedProcess:
        result = super().__call__(argv, *args, **kwargs)
        if result.returncode == 0:
            command = list(argv)
            Path(command[command.index("-o") + 1]).write_bytes(b"\x89PNG\r\n\x1a\n")
        return result


def weights(root: Path) -> SdCliSettings:
    """The four weight files a render opens, as files that exist under `root`."""
    settings = SdCliSettings(root, report_address=REPORT_INBOX)
    root.mkdir(parents=True, exist_ok=True)
    for name in settings.files:
        Path(name).write_bytes(b"weights")
    return settings


def photos(root: Path, *names: str) -> list[Path]:
    """Reference photos that exist, because a render refuses ones that do not."""
    root.mkdir(parents=True, exist_ok=True)
    placed = [root / name for name in names]
    for path in placed:
        path.write_bytes(b"\xff\xd8\xff\xe0")
    return placed


@pytest.fixture(autouse=True)
def one_card_pinned(monkeypatch):
    """Every render in this suite runs as a pod that holds one card.

    A render with no pin refuses, so the pin is stated once here; the tests
    about the pin itself set their own or take it away.
    """
    monkeypatch.setenv(render_stage.DEVICE_PIN_ENV, "1")


def test_the_fake_renderer_draws_a_panel_of_the_size_it_claims(tmp_path: Path):
    rendered = FakeRenderer().render(
        CAPTION, rendition=PANEL, seed=1, reference_photos=[], destination=tmp_path / "panel.png"
    )

    assert png_size(rendered.image_path) == (rendered.width_px, rendered.height_px)
    assert rendered.renderer == "fake"


def test_the_real_renderer_runs_the_cli_with_the_named_weights(tmp_path: Path, monkeypatch):
    processes = FakeProcesses()
    monkeypatch.setattr(render_stage.subprocess, "run", processes)
    settings = weights(tmp_path / "weights")

    SdCliRenderer(CLI, settings).render(
        CAPTION, rendition=PANEL, seed=20260308, reference_photos=[], destination=tmp_path / "panel.png"
    )

    command = processes.calls[0]
    assert "--diffusion-model" in command and settings.diffusion_model in command
    assert settings.vae in command
    assert settings.text_encoder in command
    assert settings.tokenizer in command
    # 20 steps at CFG 3.5, and no named sigma schedule: at 6 the weather gauge
    # was unreadable, and the distilled schedule is what the CPU fallback used
    # to be mistaken for.
    assert "--sigmas" not in command
    assert command[command.index("--steps") + 1] == str(render_stage.RENDER_STEPS)
    assert command[command.index("--cfg-scale") + 1] == str(render_stage.CFG_SCALE)
    assert command[command.index("--seed") + 1] == "20260308"


def test_the_render_is_one_local_process_and_no_remote_shell(tmp_path: Path, monkeypatch):
    """A pod has no host to SSH to and no key, and the card is already here.

    The stage used to start `ssh` for the render and `scp` for the picture; one
    process, named by the binary the caller was given, is the whole contract.
    """
    processes = FakeProcesses()
    monkeypatch.setattr(render_stage.subprocess, "run", processes)

    SdCliRenderer(CLI, weights(tmp_path / "weights")).render(
        CAPTION, rendition=PANEL, seed=1, reference_photos=[], destination=tmp_path / "panel.png"
    )

    assert processes.started == [CLI]
    assert not [word for command in processes.calls for word in command if word in ("ssh", "scp")]


def test_the_picture_lands_where_the_pipeline_said_it_would(tmp_path: Path, monkeypatch):
    def draw(argv, *args, **kwargs):
        command = list(argv)
        Path(command[command.index("-o") + 1]).write_bytes(b"\x89PNG\r\n\x1a\n")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(render_stage.subprocess, "run", draw)
    destination = tmp_path / "out" / "render-2026-03-08.png"

    rendered = SdCliRenderer(CLI, weights(tmp_path / "weights")).render(
        CAPTION, rendition=PANEL, seed=1, reference_photos=[], destination=destination
    )

    assert rendered.image_path == destination
    assert destination.is_file()


def test_the_reference_photos_travel_by_path_and_switch_on_index(tmp_path: Path, monkeypatch):
    processes = FakeProcesses()
    monkeypatch.setattr(render_stage.subprocess, "run", processes)
    pictures = photos(tmp_path / "photos", "milo.jpg", "mochi.jpg")

    SdCliRenderer(CLI, weights(tmp_path / "weights")).render(
        CAPTION, rendition=PANEL, seed=1, reference_photos=pictures, destination=tmp_path / "panel.png"
    )

    command = processes.calls[0]
    assert command.count("-r") == 2
    assert all(str(picture) in command for picture in pictures)
    assert "--increase-ref-index" in command
    assert "Picture" not in " ".join(command)


def test_no_photos_means_no_reference_flags(tmp_path: Path, monkeypatch):
    processes = FakeProcesses()
    monkeypatch.setattr(render_stage.subprocess, "run", processes)

    SdCliRenderer(CLI, weights(tmp_path / "weights")).render(
        CAPTION, rendition=PANEL, seed=1, reference_photos=[], destination=tmp_path / "panel.png"
    )

    assert "-r" not in processes.calls[0]
    assert "--increase-ref-index" not in processes.calls[0]


def test_a_missing_reference_photo_refuses_rather_than_inventing_a_cat(tmp_path, monkeypatch):
    """sd-cli renders an invented animal and exits 0 when a `-r` file is absent.

    The panel then shows a cat that does not live here, and nothing downstream
    can tell. Refusing is the only check that can see it.
    """
    processes = FakeProcesses()
    monkeypatch.setattr(render_stage.subprocess, "run", processes)
    absent = tmp_path / "photos" / "mochi.jpg"

    refusal = SdCliRenderer(CLI, weights(tmp_path / "weights")).render(
        CAPTION, rendition=PANEL, seed=1, reference_photos=[absent], destination=tmp_path / "panel.png"
    )

    assert isinstance(refusal, PipelineRefusal)
    assert str(absent) in refusal.reason
    # The directory it actually looked in, so the line points at the value the
    # render was given rather than at a default this module no longer holds.
    assert str(absent.parent) in refusal.reason
    assert processes.started == []


def test_a_directory_holding_no_weights_refuses_before_the_cli_is_spawned(tmp_path, monkeypatch):
    """A volume that mounted empty is a directory that exists and holds nothing.

    The path the render was aimed at is the one the storage declaration exported,
    and a wrong one is indistinguishable from an unplaced set of weights until
    something refuses. sd-cli would take the four paths, fail over them, and the
    log would blame the model.
    """
    processes = FakeProcesses()
    monkeypatch.setattr(render_stage.subprocess, "run", processes)
    empty = tmp_path / "h3image"
    empty.mkdir()

    refusal = SdCliRenderer(CLI, SdCliSettings(empty, report_address=REPORT_INBOX)).render(
        CAPTION, rendition=PANEL, seed=1, reference_photos=[], destination=tmp_path / "panel.png"
    )

    assert isinstance(refusal, PipelineRefusal)
    assert str(empty) in refusal.reason
    assert all(name in refusal.reason for name in render_stage.WEIGHT_FILE_NAMES)
    assert processes.started == []
    assert not (tmp_path / "panel.png").exists()


def test_a_weight_the_volume_does_not_carry_is_refused_before_the_cli(tmp_path, monkeypatch):
    processes = FakeProcesses()
    monkeypatch.setattr(render_stage.subprocess, "run", processes)
    settings = weights(tmp_path / "weights")
    Path(settings.diffusion_model).unlink()

    refusal = SdCliRenderer(CLI, settings).render(
        CAPTION, rendition=PANEL, seed=1, reference_photos=[], destination=tmp_path / "panel.png"
    )

    assert settings.diffusion_model in refusal.reason
    assert str(settings.directory) in refusal.reason
    assert processes.started == []


def test_a_render_that_dies_is_a_refusal_naming_the_exit_and_the_cause(tmp_path: Path, monkeypatch):
    processes = FakeProcesses(returncode=139, stderr="CUDA out of memory on device 1")
    monkeypatch.setattr(render_stage.subprocess, "run", processes)

    refusal = SdCliRenderer(CLI, weights(tmp_path / "weights")).render(
        CAPTION, rendition=PANEL, seed=1, reference_photos=[], destination=tmp_path / "panel.png"
    )

    assert refusal.stage == "render"
    assert "exited 139" in refusal.reason
    assert "out of memory" in refusal.reason


def test_a_render_that_outlives_its_budget_is_a_refusal(tmp_path: Path, monkeypatch):
    def hang(argv, *args, **kwargs):
        raise subprocess.TimeoutExpired(list(argv), kwargs["timeout"])

    monkeypatch.setattr(render_stage.subprocess, "run", hang)

    refusal = SdCliRenderer(CLI, weights(tmp_path / "weights"), timeout_seconds=600.0).render(
        CAPTION, rendition=PANEL, seed=1, reference_photos=[], destination=tmp_path / "panel.png"
    )

    assert "exceeded 600s" in refusal.reason


@pytest.mark.parametrize(
    "spawn_failure",
    [
        OSError(errno.EAGAIN, "Resource temporarily unavailable"),
        OSError(errno.EMFILE, "Too many open files"),
        OSError(errno.ENOEXEC, "Exec format error"),
    ],
    ids=["fork-pressure", "fd-pressure", "wrong-binary"],
)
def test_a_spawn_that_failed_on_the_attempt_and_not_the_host_refuses_the_night_for_the_retry(
    tmp_path: Path, monkeypatch, spawn_failure: OSError
):
    """A spawn that failed is not a host the CLI is missing from.

    `posix_spawn` answers `EAGAIN`/`ENOMEM` and `os.pipe` for the capture streams
    answers `EMFILE` as a plain `OSError`, and fd or memory pressure at the hour the
    nightly runs is a condition of the attempt and not of the configuration: marking it
    terminal publishes a flat band under a date no later run redraws, the one outcome
    the second attempt was bought to prevent. `ENOEXEC` — a binary that is no
    executable at all — has no subclass of its own and arrives as a plain `OSError`, so
    it goes with these and costs one wasted attempt.
    """

    def fail_to_spawn(argv, *args, **kwargs):
        raise spawn_failure

    monkeypatch.setattr(render_stage.subprocess, "run", fail_to_spawn)

    outcome = SdCliRenderer(CLI, weights(tmp_path / "weights")).render(
        CAPTION, rendition=PANEL, seed=1, reference_photos=[], destination=tmp_path / "panel.png"
    )

    assert isinstance(outcome, PipelineRefusal)
    assert not isinstance(outcome, TerminalRenderRefusal)
    assert "could not run" in outcome.reason


@pytest.mark.parametrize(
    "spawn_failure",
    [
        FileNotFoundError(errno.ENOENT, "No such file or directory"),
        PermissionError(errno.EACCES, "Permission denied"),
    ],
    ids=["no-such-path", "not-executable"],
)
def test_a_child_the_host_cannot_start_is_a_terminal_refusal(
    tmp_path: Path, monkeypatch, spawn_failure: OSError
):
    """The two spawn failures that are host state, and so answered word for word.

    A path the host does not hold, and a path it holds but will not let run, are both
    unchanged by a redraw under the same configuration; only these let the banner be
    published as a placeholder while the night keeps its retry.
    """

    def fail_to_spawn(argv, *args, **kwargs):
        raise spawn_failure

    monkeypatch.setattr(render_stage.subprocess, "run", fail_to_spawn)

    outcome = SdCliRenderer(CLI, weights(tmp_path / "weights")).render(
        CAPTION, rendition=PANEL, seed=1, reference_photos=[], destination=tmp_path / "panel.png"
    )

    assert isinstance(outcome, TerminalRenderRefusal)
    assert "could not run" in outcome.reason


@pytest.mark.parametrize("binary", ["", "   "])
def test_the_renderer_refuses_to_guess_where_the_cli_is(binary: str):
    with pytest.raises(ValueError, match="diffusion CLI to run"):
        SdCliRenderer(binary, SdCliSettings("weights", report_address=REPORT_INBOX))


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
@pytest.mark.parametrize(
    "child_log",
    [
        "ggml_cuda_init: CUDA driver is a stub library\n",
        "[W] auto-fit: no GPU devices; using the default backend\n",
    ],
    ids=["driver-stub", "auto-fit-no-gpu"],
)
def test_a_cpu_fallback_is_refused_rather_than_rendered(
    tmp_path: Path, monkeypatch, child_log: str, stream: str
):
    """sd-cli exits 0 and writes a picture when CUDA is a stub library.

    The only sign is a line in its log, and the picture it drew used a
    different schedule on the wrong device at ten times the cost. One line per
    case, and the lines are written here rather than read out of
    `CPU_FALLBACK_MARKS`: a suite that built its cases from that tuple would
    drop a case in silence the moment a mark was deleted from it, and a deleted
    mark is the failure this test exists for. Each line runs on both streams
    because ggml logs to stderr, and a renderer that read only stdout would have
    called every one of these renders a success.
    """
    processes = FakeProcesses(**{stream: child_log})
    monkeypatch.setattr(render_stage.subprocess, "run", processes)
    (tmp_path / "panel.png").write_bytes(b"\x89PNG\r\n\x1a\n")

    outcome = SdCliRenderer(CLI, weights(tmp_path / "weights")).render(
        CAPTION, rendition=PANEL, seed=1, reference_photos=[], destination=tmp_path / "panel.png"
    )

    assert isinstance(outcome, PipelineRefusal)
    assert outcome.stage == "render"
    assert "fell back to the CPU" in outcome.reason
    assert render_stage.GPU_DRIVER_DIRECTORY in outcome.reason


def test_a_zero_exit_that_wrote_no_picture_is_a_refusal(tmp_path: Path, monkeypatch):
    processes = FakeProcesses()
    monkeypatch.setattr(render_stage.subprocess, "run", processes)

    outcome = SdCliRenderer(CLI, weights(tmp_path / "weights")).render(
        CAPTION, rendition=PANEL, seed=1, reference_photos=[], destination=tmp_path / "panel.png"
    )

    assert isinstance(outcome, PipelineRefusal)
    assert "without writing" in outcome.reason


@pytest.mark.parametrize("pin", [None, "", "   "], ids=["unset", "empty", "blank"])
def test_no_card_pinned_refuses_before_the_model_is_loaded(tmp_path: Path, monkeypatch, pin):
    """With no pin the child inherits the host's whole device set.

    That is the collision the pin exists to prevent — a nightly job allocating
    onto the card the owner is coding against — and it arrives by defaulting,
    not by anyone choosing. Refusing is the only check that can see it: the
    render would succeed and the panel would look the same.
    """
    processes = FakeProcesses()
    monkeypatch.setattr(render_stage.subprocess, "run", processes)
    monkeypatch.delenv(render_stage.DEVICE_PIN_ENV, raising=False)
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    if pin is not None:
        monkeypatch.setenv(render_stage.DEVICE_PIN_ENV, pin)

    outcome = SdCliRenderer(CLI, weights(tmp_path / "weights")).render(
        CAPTION, rendition=PANEL, seed=1, reference_photos=[], destination=tmp_path / "panel.png"
    )

    assert isinstance(outcome, PipelineRefusal)
    assert outcome.stage == "render"
    assert "no card pinned" in outcome.reason
    assert "NVIDIA_VISIBLE_DEVICES" in outcome.reason
    assert "--render-gpu" in outcome.reason
    assert processes.started == []
    assert not (tmp_path / "panel.png").exists()


@pytest.mark.parametrize("pin", ["1", "0", "2,3", "GPU-4f7a9c"])
def test_the_pinned_card_reaches_the_cli_unchanged(tmp_path: Path, monkeypatch, pin: str):
    """A pin of one card must not arrive at the CLI as a pin of two.

    The value the pod was placed with is the whole answer: the renderer neither
    widens it nor rewrites it into `CUDA_VISIBLE_DEVICES` of its own, because
    inside a pinned container the runtime has already hidden the other cards.
    A pin naming GPU0 is the pod's decision or the operator's; what the refusal
    above refuses is a card nobody named.
    """
    processes = FakeProcesses()
    monkeypatch.setattr(render_stage.subprocess, "run", processes)
    monkeypatch.setenv(render_stage.DEVICE_PIN_ENV, pin)
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)

    SdCliRenderer(CLI, weights(tmp_path / "weights")).render(
        CAPTION, rendition=PANEL, seed=1, reference_photos=[], destination=tmp_path / "panel.png"
    )

    environment = processes.environments[0]
    assert environment[render_stage.DEVICE_PIN_ENV] == pin
    assert "CUDA_VISIBLE_DEVICES" not in environment


def test_the_cli_inherits_the_card_this_process_was_given(tmp_path: Path, monkeypatch):
    """A pod is pinned by `NVIDIA_VISIBLE_DEVICES`; a card named here is a lie.

    The driver directory is the one thing added to the environment, and only
    when it exists: a GPU pod has libcuda on the default loader path and no
    `/run/opengl-driver`.
    """
    processes = FakeProcesses()
    monkeypatch.setattr(render_stage.subprocess, "run", processes)
    monkeypatch.setenv("NVIDIA_VISIBLE_DEVICES", "1")
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/somewhere/else")
    monkeypatch.setattr(render_stage, "GPU_DRIVER_DIRECTORY", str(tmp_path))

    SdCliRenderer(CLI, weights(tmp_path / "weights")).render(
        CAPTION, rendition=PANEL, seed=1, reference_photos=[], destination=tmp_path / "panel.png"
    )

    environment = processes.environments[0]
    assert environment["NVIDIA_VISIBLE_DEVICES"] == "1"
    assert "CUDA_VISIBLE_DEVICES" not in environment
    assert environment["LD_LIBRARY_PATH"] == f"{tmp_path}{os.pathsep}/somewhere/else"


def test_a_card_is_named_only_when_the_caller_asks_for_one(tmp_path: Path, monkeypatch):
    """`--render-gpu` alone is a pin: it is how a host with no pod names a card.

    The card then travels as `CUDA_VISIBLE_DEVICES`, the one the CLI reads, and
    the pod's variable stays out of the environment because there is no pod.
    """
    processes = FakeProcesses()
    monkeypatch.setattr(render_stage.subprocess, "run", processes)
    monkeypatch.delenv(render_stage.DEVICE_PIN_ENV, raising=False)
    monkeypatch.delenv("LD_LIBRARY_PATH", raising=False)
    monkeypatch.setattr(render_stage, "GPU_DRIVER_DIRECTORY", str(tmp_path / "no-such-driver"))
    settings = replace(weights(tmp_path / "weights"), gpu_device="1")

    SdCliRenderer(CLI, settings).render(
        CAPTION,
        rendition=PANEL,
        seed=1,
        reference_photos=photos(tmp_path / "photos", "milo.jpg"),
        destination=tmp_path / "panel.png",
    )

    environment = processes.environments[0]
    assert environment["CUDA_VISIBLE_DEVICES"] == "1"
    assert "LD_LIBRARY_PATH" not in environment


def test_the_weights_are_the_named_files_under_the_directory_the_render_was_given(tmp_path: Path):
    """The file names are the model's; the directory is the host's.

    Moving the volume changes the directory and nothing else: the four names are
    what the CLI is handed and what the placement step refuses to leave a gap in.
    """
    settings = SdCliSettings(tmp_path / "llama-models", report_address=REPORT_INBOX)

    assert [Path(name).name for name in settings.files] == list(render_stage.WEIGHT_FILE_NAMES)
    assert all(Path(name).is_relative_to(tmp_path / "llama-models") for name in settings.files)


def test_settings_refuse_a_directory_nothing_named():
    """An empty `FORECATS_MODEL_DIRECTORY` is an unset one, not a relative render."""
    with pytest.raises(ValueError, match="weight files are read from"):
        SdCliSettings("   ", report_address=REPORT_INBOX)


def test_settings_refuse_a_licensed_model_with_nothing_to_report_it_to():
    """The H3 weights are licensed to the owner, not owned, and the grant is the reason.

    It permits the render only while a way to report a suspected violation of it
    stays reachable from what is published, so a configuration naming the weights
    and no address draws nothing — refused where the weights are named, which is
    the one place a caller cannot forget it.
    """
    for blank in ("", "   "):
        with pytest.raises(ValueError, match=REPORT_ADDRESS_ENV):
            SdCliSettings("weights", report_address=blank)


def test_the_timeout_covers_the_schedule_it_is_given():
    """A timeout sized for another schedule blames the transport for arithmetic.

    The ceiling scales with the schedule and the load allowance, not a fixed
    number: the allowance carries a measured concurrent load (the claim's wake
    streams the same NVMe while the render loads its weights). What the bound
    enforces is a change to the multiplier, not a crank of a constant - the
    load allowance is measured, so raising it keeps the formula honest.
    """
    sampling = render_stage.RENDER_STEPS * render_stage.SECONDS_PER_STEP

    assert render_stage.RENDER_TIMEOUT_SECONDS > sampling
    assert render_stage.RENDER_TIMEOUT_SECONDS < (
        sampling + render_stage.WEIGHT_LOAD_ALLOWANCE_SECONDS * 2
    ), "not a licence to hang forever"




def test_the_day_is_drawn_at_the_shapes_its_two_surfaces_have():
    """The panel is the e-ink display's 5:3 and the banner a dashboard's 3:1.

    Both numbers are measurements of a surface, not preferences, and the square
    they replaced is what no longer exists: a run that drew it would publish a
    picture no surface of the house is the right shape for.
    """
    assert [(r.name, r.width_px, r.height_px) for r in RENDITIONS] == [
        ("panel", 800, 480),
        ("banner", 1536, 512),
    ]


def test_a_rendition_states_its_shape_reduced():
    """The ratio a caption names is the size reduced, not the pixel count.

    "1536:512" is a true statement about the banner and not the shape anybody
    calls it by, and the caption stage interpolates this property into the words
    the model is told to compose for.
    """
    assert Rendition("banner", 1440, 480).ratio == "3:1"

    for rendition in RENDITIONS:
        width, height = (int(part) for part in rendition.ratio.split(":"))
        assert gcd(width, height) == 1, f"{rendition.name} states {rendition.ratio} unreduced"
        assert width * rendition.height_px == height * rendition.width_px


def test_a_rendition_without_a_surface_or_a_shape_is_refused_where_it_is_named():
    with pytest.raises(ValueError, match="positive width and height"):
        Rendition("   ", 800, 480)
    with pytest.raises(ValueError, match="positive width and height"):
        Rendition("banner", 1536, 0)


def test_each_rendition_reaches_the_cli_at_its_own_shape(tmp_path: Path, monkeypatch):
    """One CLI call per rendition, and the shape is the only thing that differs.

    A diffusion model draws one seed at one aspect ratio, so the two surfaces are
    two calls; the frame each is asked for is the line that decides which of the
    two pictures a caller gets back.
    """
    processes = FakeProcesses()
    monkeypatch.setattr(render_stage.subprocess, "run", processes)
    settings = weights(tmp_path / "weights")
    renderer = SdCliRenderer(CLI, settings)

    for rendition in RENDITIONS:
        renderer.render(
            CAPTION,
            rendition=rendition,
            seed=20260308,
            reference_photos=[],
            destination=tmp_path / f"{rendition.name}.png",
        )

    shapes = [
        (command[command.index("-W") + 1], command[command.index("-H") + 1])
        for command in processes.calls
    ]
    assert shapes == [("800", "480"), ("1536", "512")]
    assert "1024" not in " ".join(processes.calls[0])


def test_both_renditions_are_drawn_from_one_seed_one_style_and_one_set_of_photos(
    tmp_path: Path, monkeypatch
):
    """Two drawings of one scene: everything but the frame is the same call.

    The seed is the date and the reference photos are the animals, so a banner that
    drifted from the panel in either of those is a different day's picture, and the
    sidecar would name one payload for two files.
    """
    processes = DrawingProcesses()
    monkeypatch.setattr(render_stage.subprocess, "run", processes)
    settings = weights(tmp_path / "weights")
    pictures = photos(tmp_path / "photos", "milo.jpg", "mochi.jpg")
    renderer = SdCliRenderer(CLI, settings)

    drawn = [
        renderer.render(
            CAPTION,
            rendition=rendition,
            seed=20260308,
            reference_photos=pictures,
            destination=tmp_path / f"{rendition.name}.png",
        )
        for rendition in RENDITIONS
    ]

    assert len(processes.calls) == 2
    seeds = {command[command.index("--seed") + 1] for command in processes.calls}
    assert seeds == {"20260308"}
    assert {tuple(r.reference_photos) for r in drawn} == {tuple(pictures)}
    assert {r.seed for r in drawn} == {20260308}
    assert [(r.rendition, r.width_px, r.height_px) for r in drawn] == [
        ("panel", 800, 480),
        ("banner", 1536, 512),
    ]


def test_a_placeholder_is_a_picture_at_the_shape_of_the_one_that_refused(tmp_path: Path):
    """A rendition that refused still has to be a file the page can lay out.

    The placeholder is drawn at the size the missing picture would have been, and
    carries the reason rather than the weights: a sidecar that named the weight
    files a render never ran would describe a command that never happened.
    """
    rendered = draw_placeholder(
        BANNER,
        CAPTION,
        seed=20260308,
        destination=tmp_path / "out" / "render-2026-03-08-banner.png",
        renderer="sd-cli",
        reason="sd-cli: no card pinned",
    )

    assert png_size(rendered.image_path) == (1536, 512)
    assert rendered.placeholder_reason == "sd-cli: no card pinned"
    assert rendered.weights == ()
    assert rendered.prompt == CAPTION.text
