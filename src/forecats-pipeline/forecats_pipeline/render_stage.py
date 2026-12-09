"""Stage 3: make the pictures.

A day is drawn twice: the panel the wall hangs, and the banner a page loads above
its text. A diffusion model draws one seed at one aspect ratio and cannot redraw
that same picture wider, so the two shapes are two drawings of one scene brief,
and the seed is the only thing they are promised to share.

Two implementations of one `Renderer` contract, called once per rendition.
`FakeRenderer` writes a placeholder PNG and is what the suite runs against — the
chain is testable with no GPU and no weights on disk. `SdCliRenderer` is the real
one: it runs the diffusion CLI as a child process, in this container, on the card
this container was placed on.

Nothing here reaches another host. The stage used to SSH to the box with the
cards and scp the PNG back, which asked a pod for a hostname and an SSH key in
order to use the GPU already attached to it, and left that pod holding a card
nothing inside it touched. The weights, the reference photos and the CLI arrive
as mounted volumes and a store path on `PATH`; `RUNBOOK.md` names the claims and
the step that fills them.
"""

import os
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from math import gcd
from pathlib import Path
from struct import Struct
from typing import Protocol
from zlib import crc32, compressobj

from forecats_pipeline.contracts import Caption, PipelineRefusal
from image_processing import PANEL_SIZE

__all__ = [
    "BANNER",
    "MODEL_DIRECTORY_ENV",
    "PANEL",
    "PHOTO_DIRECTORY_ENV",
    "RENDITIONS",
    "RENDER_TIMEOUT_SECONDS",
    "REPORT_ADDRESS_ENV",
    "WEIGHT_FILE_NAMES",
    "FakeRenderer",
    "Rendered",
    "Rendition",
    "Renderer",
    "SdCliRenderer",
    "SdCliSettings",
    "TerminalRenderRefusal",
    "draw_placeholder",
]

# sd-cli needs the real `libcuda.so.1` on `LD_LIBRARY_PATH`. Without it CUDA does
# not fail: it initialises against the stub driver in a nix CUDA build closure,
# logs "no GPU devices", and renders on the CPU. Same exit code, same output
# file, a different sampler schedule, roughly ten times the wall time. On a
# NixOS host the real driver sits in this directory; a GPU pod has it on the
# default loader path instead, so the directory is prepended when it exists
# rather than exported unconditionally. Nothing about the picture says so, which
# is why the renderer reads the log instead of trusting the exit status.
GPU_DRIVER_DIRECTORY = "/run/opengl-driver/lib"

# What sd-cli prints when it has quietly given up on the GPU.
CPU_FALLBACK_MARKS = ("CUDA driver is a stub library", "no GPU devices")

# The card a render may use is named from outside this module: a pod carries the
# one it was placed on in this variable, and `--render-gpu` is for a host with no
# such pin. With neither, the child inherits every card on the host — GPU0, the
# owner's live session, included — which is the collision the pin exists to
# prevent, so an absent pin refuses and nothing here may choose a card of its own.
DEVICE_PIN_ENV = "NVIDIA_VISIBLE_DEVICES"

# The two directories a render reads, named by the environment and never here.
# They are where the `forecats-weights` and `forecats-photos` volumes mount, and
# the storage declaration that creates those directories is what exports them:
# `forecatsStorage` in nix/services/k3s.nix, through the package wrapper. A path
# written in this module would be a second answer, and the quieter one — a render
# would go on reading the directory a moved volume left behind.
MODEL_DIRECTORY_ENV = "FORECATS_MODEL_DIRECTORY"
PHOTO_DIRECTORY_ENV = "FORECATS_PHOTO_DIRECTORY"

# The four files a render opens, in the order sd-cli names them. The names are
# the model's and belong here; the directory that holds them is the host's, and
# arrives as `SdCliSettings.directory`.
WEIGHT_FILE_NAMES = (
    "minimax_h3_image_pruned-Q3_K_M.gguf",
    "vae_diffusion_pytorch_model.safetensors",
    "p-h3-image_text_encoder_int8_convrot.safetensors",
    "p-h3-image_tokenizer.json",
)

# Where a viewer sends a concern about a picture this renderer drew. Named by the
# environment and never defaulted here: the address is the owner's own, it is
# personal data, and an inbox this module invented would satisfy the code and not
# the obligation.
REPORT_ADDRESS_ENV = "FORECATS_REPORT_ADDRESS"

# The schedule, in one place. The timeout used to be a separate number sized for
# a 6-step run, so moving to 20 steps made every render die at 600 s with a
# message that blamed ssh. Anything that has to agree with the schedule is now
# derived from it.
RENDER_STEPS = 20
CFG_SCALE = 3.5

# Measured on a TITAN RTX at 1024x1024: about 35 s a step once the weights are
# resident. The allowance is for loading 18 GB of weights on a host whose page
# cache is competing with a serving model, which has been observed to cost
# minutes rather than seconds.
#
# The budget is one render call's and a nightly spends it once per rendition — the
# term `render_budget.py` takes from here when it sums the render pod's deadline. The
# widest rendition drawn, 1536x512, measured 232 s end to end on a TITAN on
# 2026-12-05 — fewer pixels than the 1024x1024 the 35 s was measured at — so what
# the allowance buys is the weight load, not the sampling.
SECONDS_PER_STEP = 35.0
WEIGHT_LOAD_ALLOWANCE_SECONDS = 420.0

RENDER_TIMEOUT_SECONDS = RENDER_STEPS * SECONDS_PER_STEP + WEIGHT_LOAD_ALLOWANCE_SECONDS

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True)
class Rendition:
    """One surface the day is drawn for, and the shape it is drawn at.

    The name is the key `COMPOSITION_BY_RENDITION` in the caption stage is keyed
    by: a surface added here with no clause there is a caption stage that refuses,
    not a picture drawn at one shape and published under another.

    The sizes are measurements and not preferences. The panel is the e-ink
    display's 5:3 because the display is the surface the archive is kept for. The
    banner is 1536x512: of the two 3:1 sizes tried on 2026-12-05 the wider held
    identity and line work at 232 s on a TITAN, and the narrower 1440x480 fallback
    the decision carried was never needed.
    """

    name: str
    width_px: int
    height_px: int

    def __post_init__(self) -> None:
        if not self.name.strip() or self.width_px <= 0 or self.height_px <= 0:
            raise ValueError(
                f"{self.name!r} is not a rendition: it needs the name of the surface "
                "it is drawn for and a positive width and height to draw it at"
            )

    @property
    def ratio(self) -> str:
        """The shape in the reduced `W:H` form a caption names a frame in.

        A diffusion model draws one seed at one aspect ratio and is told which
        one in words, so the words are arithmetic on the size the pixels are
        drawn at: a re-sized surface changes them and nothing else can.
        """
        divisor = gcd(self.width_px, self.height_px)
        return f"{self.width_px // divisor}:{self.height_px // divisor}"


# Measured against the pinned sd-cli (532d2c1), not only asked of it: on a TITAN on
# 2026-12-07 `-W 800 -H 480` and `-W 1536 -H 512` each wrote exactly the requested
# pixels, with none of the latent-grid rounding a diffusion CLI commonly applies —
# which is what makes the panel's shape, no multiple of 64, worth asking about. The
# publish gate compares a finished render's decoded shape to these two numbers
# (`publish_stage._bytes_refusal`), so it holds for a build measured this way alone.

# The device file is this rendition dithered with nothing resized between them, so
# the shape is the Spectra6 glass's own — `image_processing.PANEL_SIZE` — and not a
# preference the render stage holds alone.
PANEL = Rendition("panel", PANEL_SIZE.width, PANEL_SIZE.height)
BANNER = Rendition("banner", 1536, 512)

# Drawn in this order, and the panel first: it is the file a day is named by, and
# the bytes every derived rendition is cut from.
RENDITIONS: tuple[Rendition, ...] = (PANEL, BANNER)


@dataclass(frozen=True)
class Rendered:
    """One rendition that exists, and what it took to draw it.

    `weights` and `reference_photos` are paths, not digests: a provenance field
    must not cost a read of the 18 GB it describes, and the digests of what is on
    the volume are the placement step's job (`stage_inputs.py`), taken when the
    bytes arrived.

    `placeholder_reason` is set when nothing was drawn. It rides on the value
    rather than beside it because a flat colour that cannot be told from a render
    afterwards is the state this record exists to prevent.
    """

    rendition: str
    image_path: Path
    renderer: str
    prompt: str
    seed: int
    width_px: int
    height_px: int
    weights: tuple[str, ...]
    reference_photos: tuple[Path, ...]
    placeholder_reason: str | None = None


@dataclass(frozen=True)
class TerminalRenderRefusal(PipelineRefusal):
    """A render refusal the nightly's second attempt would answer word for word.

    The claimer retries an attempt whose render Job failed, and what the retry buys
    is a redraw of the same day under the same configuration. A cause that lives in
    the configuration rather than in the attempt is answered identically by attempt
    two, and marking it here is what lets the banner be published as a placeholder
    beside the panel instead of spending the night's only retry on it.

    Every other refusal this stage answers with is a plain `PipelineRefusal`, and the
    pipeline reads an unmarked one as worth the second attempt: a retry costs one
    render inside a run deadline that already budgets two attempts, and the opposite
    mistake costs a flat band published under a date no later run redraws.
    """


class Renderer(Protocol):
    """Answers "draw this caption for this surface" and says which picture it drew."""

    name: str

    def render(
        self,
        caption: Caption,
        *,
        rendition: Rendition,
        seed: int,
        reference_photos: Sequence[Path],
        destination: Path,
    ) -> Rendered | PipelineRefusal: ...


class FakeRenderer:
    """A `Renderer` that writes a flat-colour PNG and never asks for a GPU.

    The placeholder is a real, decodable PNG at the rendition's own size so that
    everything downstream — copying, sidecars, the e-ink conversion — sees a
    picture shaped like the real thing, at the shape that rendition has.
    """

    name = "fake"

    def __init__(self, weights: Sequence[str] = ()) -> None:
        self._weights = tuple(weights)

    def render(
        self,
        caption: Caption,
        *,
        rendition: Rendition,
        seed: int,
        reference_photos: Sequence[Path],
        destination: Path,
    ) -> Rendered:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(
            _placeholder_png(rendition.width_px, rendition.height_px, caption.text)
        )
        return Rendered(
            rendition=rendition.name,
            image_path=destination,
            renderer=self.name,
            prompt=caption.text,
            seed=seed,
            width_px=rendition.width_px,
            height_px=rendition.height_px,
            weights=self._weights,
            reference_photos=tuple(reference_photos),
        )


def draw_placeholder(
    rendition: Rendition,
    caption: Caption,
    *,
    seed: int,
    destination: Path,
    renderer: str,
    reason: str,
) -> Rendered:
    """The bytes a rendition that refused is published with.

    The placeholder stands in for the rendition that refused, for the day it is
    published under and for no other: a published date is never drawn again, because
    every later run finds the panel and skips, so the flat band is that day's banner
    for good and not a state the next night returns from. Only a rendition whose
    absence leaves the day's own file a real drawing reaches a published directory;
    a placeholder for the panel refuses the day instead of standing in for it.

    It is a real, decodable PNG at the rendition's own size, so the page, the derived
    thumbnail and the device pass all see a picture shaped like the one missing.

    `reason` travels with it, which is why this returns a `Rendered` and not the
    bytes: a flat colour is honest only while the sidecar beside it says what it is
    and why.

    It stands in for a `TerminalRenderRefusal` alone. A refusal the second attempt
    could change never reaches it: that attempt redraws the day, and a placeholder
    published for a cause the retry would have passed is the one outcome the retry
    cannot undo.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(
        _placeholder_png(
            rendition.width_px, rendition.height_px, f"{rendition.name}:{caption.text}"
        )
    )
    return Rendered(
        rendition=rendition.name,
        image_path=destination,
        renderer=renderer,
        prompt=caption.text,
        seed=seed,
        width_px=rendition.width_px,
        height_px=rendition.height_px,
        # Nothing was drawn, so no weight file was opened and no reference photo
        # was read: naming the ones the render would have used would let the
        # sidecar describe a command that never ran.
        weights=(),
        reference_photos=(),
        placeholder_reason=reason,
    )


@dataclass(frozen=True)
class SdCliSettings:
    """Which directory's weight files a render opens, on which card, and where a
    complaint about its output goes.

    The directory is required, never defaulted: it is the mount point of the
    weights volume, which the storage declaration owns, and a default here would
    be a location the declaration is free to have moved away from. The four files
    under it are named by `WEIGHT_FILE_NAMES`.

    The report address is required by a different authority: those four files are
    the MiniMax H3 model, licensed to the owner rather than owned, and the grant
    keeps its permission only while the owner keeps a mechanism for reporting a
    suspected violation of the agreement or its acceptable use policy reachable
    from what they publish. A licensed render with no address is not a
    configuration, so the check sits on the settings and not on the call site that
    happens to build them.
    """

    directory: str | Path
    report_address: str
    gpu_device: str | None = None
    # Key-value args handed to the CLI's `--ref-image-args`, verbatim, or empty
    # for the preset the model definition carries. The references are the only
    # channel that carries a pose into the render: the model definition routes
    # them to the DiT as VAE latents (the qwen preset), which is what made every
    # panel echo the reference photos' sitting composition — measured and
    # rendered both ways on 2026-11-28, one caption, one seed, two pictures.
    # `pass_to_dit=false` keeps the photos on the vision conditioner, where they
    # say who the cats are, and leaves the pose to the scene brief.
    ref_image_args: str = ""

    def __post_init__(self) -> None:
        if not str(self.directory).strip():
            raise ValueError("directory must be the directory the weight files are read from")
        if not str(self.report_address).strip():
            raise ValueError(
                "report_address must name an inbox a viewer of the panel can reach: the "
                "weights this render opens are licensed, not owned, and the licence obliges "
                "the owner to keep a way to report a suspected violation of it reachable "
                f"from the panel; {REPORT_ADDRESS_ENV} carries the address to the render"
            )

    @property
    def diffusion_model(self) -> str:
        return self._file(WEIGHT_FILE_NAMES[0])

    @property
    def vae(self) -> str:
        return self._file(WEIGHT_FILE_NAMES[1])

    @property
    def text_encoder(self) -> str:
        return self._file(WEIGHT_FILE_NAMES[2])

    @property
    def tokenizer(self) -> str:
        return self._file(WEIGHT_FILE_NAMES[3])

    @property
    def weights(self) -> tuple[str, ...]:
        return (self.diffusion_model, self.vae, self.text_encoder)

    @property
    def files(self) -> tuple[str, ...]:
        """Every weight-side file the CLI is handed, tokenizer included."""
        return (*self.weights, self.tokenizer)

    def _file(self, name: str) -> str:
        return str(Path(self.directory) / name)


class SdCliRenderer:
    """The real renderer: the diffusion CLI, run here, on the card held here."""

    name = "sd-cli"

    def __init__(
        self,
        binary: str,
        settings: SdCliSettings,
        *,
        timeout_seconds: float = RENDER_TIMEOUT_SECONDS,
    ) -> None:
        if not binary.strip():
            raise ValueError("binary must be the diffusion CLI to run")
        self._binary = binary
        self._settings = settings
        self._timeout_seconds = timeout_seconds

    def render(
        self,
        caption: Caption,
        *,
        rendition: Rendition,
        seed: int,
        reference_photos: Sequence[Path],
        destination: Path,
    ) -> Rendered | PipelineRefusal:
        if self._pinned_device() is None:
            return PipelineRefusal(stage="render", reason=self._unpinned_reason())

        absent = self._absent_inputs(reference_photos)
        if absent:
            return PipelineRefusal(stage="render", reason=self._absent_reason(absent))

        # The CLI writes the picture itself, so the directory has to exist first
        # and a refusal after this point may leave a partial file behind.
        destination.parent.mkdir(parents=True, exist_ok=True)
        argv = self._command(
            caption, rendition, seed=seed, reference_photos=reference_photos, destination=destination
        )
        log = self._run(argv)
        if isinstance(log, PipelineRefusal):
            return log
        if any(mark in log for mark in CPU_FALLBACK_MARKS):
            # It exited 0 and wrote a picture. It drew that picture on the CPU,
            # on a different schedule, at ten times the cost.
            return PipelineRefusal(
                stage="render",
                reason=(
                    f"{self.name}: no usable GPU, so the model fell back to the CPU "
                    f"({next(mark for mark in CPU_FALLBACK_MARKS if mark in log)}); the real "
                    f"libcuda must be on LD_LIBRARY_PATH ({GPU_DRIVER_DIRECTORY} on a NixOS host)"
                ),
            )
        if not destination.is_file():
            return PipelineRefusal(
                stage="render",
                reason=f"{self.name}: exited 0 without writing {destination}",
            )

        return Rendered(
            rendition=rendition.name,
            image_path=destination,
            renderer=self.name,
            prompt=caption.text,
            seed=seed,
            width_px=rendition.width_px,
            height_px=rendition.height_px,
            weights=self._settings.weights,
            reference_photos=tuple(reference_photos),
        )

    def _pinned_device(self) -> str | None:
        """The card this render was told it holds, or `None` when nothing says.

        `--render-gpu` is a caller naming a card on a host with no pod pin; the
        pod's own pin is the environment's, and it is read as it stands — a pin
        of one card must not arrive at the CLI as a pin of two.
        """
        explicit = _named_device(self._settings.gpu_device)
        if explicit is not None:
            return explicit
        return _named_device(os.environ.get(DEVICE_PIN_ENV))

    def _unpinned_reason(self) -> str:
        return (
            f"{self.name}: no card pinned — {DEVICE_PIN_ENV} is unset and no card was named "
            f"with --render-gpu, so the render would inherit every card on the host and may "
            f"take the one the owner is working on; run it in a pod pinned by "
            f"{DEVICE_PIN_ENV}, or pass --render-gpu (SdCliSettings.gpu_device)"
        )

    def _absent_inputs(self, reference_photos: Sequence[Path]) -> tuple[Path, ...]:
        """The files this render was told to open and cannot find.

        A weight that is absent says a volume mounted as an empty directory. A
        photo that is absent is the worse half: sd-cli renders an invented
        animal, exits 0, and the panel shows a cat that does not live here.
        """
        expected = [Path(name) for name in self._settings.files]
        expected.extend(reference_photos)
        return tuple(path for path in expected if not path.is_file())

    def _absent_reason(self, absent: Sequence[Path]) -> str:
        named = ", ".join(str(path) for path in absent)
        weights_directory = str(self._settings.directory)
        # The other directories are read off the paths this render was handed, not
        # off a constant of this module: a refusal that quoted a default would
        # point at a directory that exists while the volume it was aimed at sits
        # somewhere else.
        elsewhere = dict.fromkeys(
            str(path.parent) for path in absent if str(path.parent) != weights_directory
        )
        where = weights_directory
        if elsewhere:
            where = f"{weights_directory} and its reference photos from {', '.join(elsewhere)}"
        return (
            f"{self.name}: no such file — {named}; this render reads its weights from {where}, "
            "so an absent file is a volume that mounted empty (see RUNBOOK.md)"
        )

    def _command(
        self,
        caption: Caption,
        rendition: Rendition,
        *,
        seed: int,
        reference_photos: Sequence[Path],
        destination: Path,
    ) -> list[str]:
        settings = self._settings
        argv = [
            self._binary,
            "--diffusion-model",
            settings.diffusion_model,
            "--vae",
            settings.vae,
            "--llm",
            settings.text_encoder,
            "--tokenizer",
            settings.tokenizer,
            "-p",
            caption.text,
            "--cfg-scale",
            str(CFG_SCALE),
            # 20 steps, not the 6-step distilled schedule: at 6 the weather
            # gauge came out unreadable. Roughly twelve minutes a panel against
            # two, which a nightly job on an otherwise idle GPU can afford.
            "--steps",
            str(RENDER_STEPS),
            "--sampling-method",
            "euler",
            "--rng",
            "cpu",
            "--seed",
            str(seed),
            "-W",
            str(rendition.width_px),
            "-H",
            str(rendition.height_px),
            "-o",
            str(destination),
        ]
        for photo in reference_photos:
            argv += ["-r", str(photo)]
        if reference_photos:
            argv.append("--increase-ref-index")
        if self._settings.ref_image_args.strip():
            argv += ["--ref-image-args", self._settings.ref_image_args.strip()]
        return argv

    def _child_environment(self) -> dict[str, str]:
        """This process's environment, plus the one thing the CLI cannot default.

        The card is not chosen here. A pod is pinned by `NVIDIA_VISIBLE_DEVICES`,
        and the nvidia runtime then hides the other cards from inside the
        container, so a device named here would name one the render cannot see.
        `--render-gpu` is for a host with no such pin; there GPU0 is the owner's
        live session and a nightly job that stole it would be noticed in seconds.
        """
        environment = dict(os.environ)
        explicit = _named_device(self._settings.gpu_device)
        if explicit is not None:
            environment["CUDA_VISIBLE_DEVICES"] = explicit
        if Path(GPU_DRIVER_DIRECTORY).is_dir():
            current = environment.get("LD_LIBRARY_PATH", "")
            environment["LD_LIBRARY_PATH"] = (
                GPU_DRIVER_DIRECTORY if not current else f"{GPU_DRIVER_DIRECTORY}{os.pathsep}{current}"
            )
        return environment

    def _run(self, argv: Sequence[str]) -> str | PipelineRefusal:
        command = list(argv)
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=self._timeout_seconds,
                env=self._child_environment(),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return PipelineRefusal(
                stage="render",
                reason=f"{self.name}: {command[0]} exceeded {self._timeout_seconds:g}s and was killed",
            )
        except (FileNotFoundError, PermissionError) as error:
            # The two ways CPython says the child never started for a fact about the host
            # that no redraw changes: the CLI is not a path this host holds
            # (`FileNotFoundError`), or it is a path and is not executable
            # (`PermissionError`). `ENOEXEC` — a binary that is no executable at all —
            # has no subclass of its own and arrives as a plain `OSError`, so it falls to
            # the clause below and costs one wasted attempt: a wrong binary is an
            # operator-fixable state, and the wasted attempt is the honest price of never
            # drawing a flat band over pressure.
            return TerminalRenderRefusal(
                stage="render", reason=f"{self.name}: could not run {command[0]}: {error}"
            )
        except OSError as error:
            # `posix_spawn` under `EAGAIN`/`ENOMEM`, and `os.pipe` for the capture streams
            # under `EMFILE`: the memory and fd pressures the nightly's second attempt is
            # priced for, so the day keeps its retry rather than publishing a band under
            # a date no later run redraws.
            return PipelineRefusal(
                stage="render", reason=f"{self.name}: could not run {command[0]}: {error}"
            )

        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()[-400:]
            return PipelineRefusal(
                stage="render",
                reason=f"{self.name}: {command[0]} exited {completed.returncode}: {detail}",
            )
        # Both streams, because ggml logs to stderr and the CPU-fallback marker is
        # a ggml line: a log made of stdout alone would be a fallback that read as
        # a render. The caller reads this only for those markers.
        return (completed.stdout or "") + (completed.stderr or "")


def _named_device(value: str | None) -> str | None:
    """`value` when it names a card, `None` when it is absent or blank.

    A `--render-gpu ''` from a shell is an unset one, and exporting it as
    `CUDA_VISIBLE_DEVICES` would hide every card rather than name none.
    """
    return value if value is not None and value.strip() else None


def _placeholder_png(width: int, height: int, tint_by: str) -> bytes:
    """A valid PNG of the requested size, coloured by a hash of the caption."""
    digest = sha256(tint_by.encode()).digest()
    tint = bytes(digest[index] for index in range(3))
    row = b"\x00" + tint * width
    raw = row * height
    return (
        _PNG_SIGNATURE
        + _chunk(b"IHDR", Struct(">IIBBBBB").pack(width, height, 8, 2, 0, 0, 0))
        + _chunk(b"IDAT", _deflate(raw))
        + _chunk(b"IEND", b"")
    )


def _deflate(raw: bytes) -> bytes:
    compressor = compressobj()
    return compressor.compress(raw) + compressor.flush()


def _chunk(kind: bytes, body: bytes) -> bytes:
    return (
        Struct(">I").pack(len(body)) + kind + body + Struct(">I").pack(crc32(kind + body) & 0xFFFF_FFFF)
    )
