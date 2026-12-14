"""API publique du module de mixage (point d'entrée documenté pour le groupe 3).

Exemple d'utilisation depuis l'application intégrée ::

    from module_mixage import api

    projet = api.create_project("Interview")
    api.import_group1_tracks(projet, "workspace/voix/manifest.json")   # pistes du groupe 1
    api.import_files(projet, ["musique.mp3"], track="musique")
    api.fit_music_to_voices(projet)                                     # boucle la musique
    projet.ducking.enabled = True
    resultat = api.mix_project(projet, "workspace/mix/mix_final.wav",
                               progress=lambda f, msg: print(f"{f:.0%} {msg}"))
    print(resultat.path, resultat.duration, resultat.sample_rate)

Toutes les fonctions lèvent des sous-classes de :class:`MixageError` avec un
message lisible par l'utilisateur.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import dataclass, asdict, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .core import editing
from .core.audio_io import AudioLibrary, write_mp3, write_wav
from .core.engine import RenderCancelled, RenderStats, render_project
from .core.errors import MixageError, ProjectError
from .core.models import Clip, Project, Track, TrackKind
from .integration.contracts import MIX_SCHEMA
from .integration.group1_adapter import assign_roles, specs_from_group1, validate_specs

log = logging.getLogger(__name__)

ProgressCallback = Callable[[float, str], None]


@dataclass
class ExportResult:
    """Résultat d'un mixage exporté (données du contrat groupe 2 -> groupe 3)."""

    path: str
    format: str
    duration: float
    sample_rate: int
    channels: int
    peak_dbfs: float
    rms_dbfs: float
    limiter_reduction_db: float
    other_paths: list[str] = field(default_factory=list)   # ex. le MP3 quand format="both"
    manifest_path: str | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------------- projets

def create_project(name: str = "Nouveau projet", sample_rate: int = 48000, channels: int = 2,
                   default_tracks: bool = True) -> Project:
    """Crée un projet vide ; par défaut avec les 4 pistes standards."""
    p = Project(name=name, sample_rate=int(sample_rate), channels=int(channels))
    p.validate()
    if default_tracks:
        editing.ensure_default_tracks(p)
    return p


def load_project(path: str | os.PathLike) -> Project:
    return Project.load(path)


def save_project(project: Project, path: str | os.PathLike | None = None) -> str:
    return project.save(path)


def _resolve_track(project: Project, track: Track | str | TrackKind | None, default_kind=TrackKind.AUTRE) -> Track:
    if isinstance(track, Track):
        return track
    if track is None:
        return project.add_track(f"Piste {len(project.tracks) + 1}", default_kind)
    for t in project.tracks:
        if t.id == track or t.name == track:
            return t
    try:
        kind = TrackKind(track)
    except ValueError:
        return project.add_track(str(track), default_kind)
    for t in project.tracks:
        if t.kind == kind:
            return t
    return project.add_track(kind.label, kind)


def import_files(project: Project, paths: list[str | os.PathLike], track: Track | str | TrackKind | None = None,
                 library: AudioLibrary | None = None, start: float | None = None) -> list[Clip]:
    """Importe plusieurs fichiers sur une piste, **bout à bout** dans l'ordre donné.

    ``track`` : objet piste, identifiant, nom, ou rôle (``"musique"``...). Si
    ``None``, une nouvelle piste est créée.
    """
    if not paths:
        raise MixageError("Aucun fichier à importer.")
    library = library or AudioLibrary(project.sample_rate, project.channels)
    t = _resolve_track(project, track)
    clips = []
    for i, p in enumerate(paths):
        clips.append(editing.add_clip(project, t, str(p), library, start=start if i == 0 else None))
    return clips


def import_group1_tracks(project: Project, payload: Any, library: AudioLibrary | None = None,
                         one_track_per_voice: bool = True) -> list[Track]:
    """Importe les pistes vocales produites par le groupe 1.

    ``payload`` : manifeste ``audiovision.tracks/v1`` (chemin ou dict), dossier
    de WAV, liste de chemins ou liste d'objets/dicts ayant un ``path``.
    Chaque voix est placée sur sa piste selon son rôle, à partir de t = 0
    (les voix séparées d'un même enregistrement restent ainsi synchronisées).
    """
    specs = assign_roles(specs_from_group1(payload))
    warnings = validate_specs(specs)
    library = library or AudioLibrary(project.sample_rate, project.channels)
    tracks: list[Track] = []
    for s in specs:
        kind = TrackKind(s.role)
        target = None
        if not one_track_per_voice:
            target = next((t for t in project.tracks if t.kind == kind), None)
        if target is None:
            target = next((t for t in project.tracks if t.kind == kind and not t.clips), None)
        if target is None:
            target = project.add_track(s.name, kind)
        editing.add_clip(project, target, s.path, library, start=0.0 if not target.clips else None, name=s.name)
        tracks.append(target)
    project.metadata.setdefault("import_warnings", []).extend(warnings)
    return tracks


def fit_music_to_voices(project: Project, track: Track | str | None = None, **kwargs) -> Clip:
    """Boucle la musique pour couvrir les voix. Voir :func:`core.editing.fit_music_to_voices`."""
    if track is None:
        t = next((t for t in project.tracks if t.kind == TrackKind.MUSIQUE and t.clips), None)
        if t is None:
            raise ProjectError("Aucune piste musique contenant un fichier.")
    else:
        t = _resolve_track(project, track)
    return editing.fit_music_to_voices(project, t.id, **kwargs)


# --------------------------------------------------------------------------- export

def _safe_output(project: Project, output: Path, overwrite: bool) -> Path:
    """Garantit qu'on n'écrase jamais un fichier source, ni (par défaut) un fichier existant."""
    out = output.resolve()
    sources = {os.path.normcase(str(Path(c.source).resolve())) for _, c in project.iter_clips()}
    if os.path.normcase(str(out)) in sources:
        raise MixageError("Le fichier de sortie est un fichier source du projet : choisissez un autre nom.")
    if out.exists() and not overwrite:
        i = 1
        while True:
            cand = out.with_name(f"{out.stem}_{i}{out.suffix}")
            if not cand.exists():
                return cand
            i += 1
    return out


def mix_project(project: Project | str | os.PathLike, output: str | os.PathLike, format: str | None = None,
                bit_depth: str = "pcm24", mp3_bitrate: int = 192, overwrite: bool = False,
                progress: ProgressCallback | None = None, cancel: threading.Event | None = None,
                library: AudioLibrary | None = None, write_manifest: bool = True) -> ExportResult:
    """Mixe le projet et exporte le résultat.

    :param project:  objet :class:`Project` ou chemin d'un fichier ``.avproj``.
    :param output:   fichier de sortie. L'extension (.wav / .mp3) fixe le format si ``format`` est None.
    :param format:   ``"wav"``, ``"mp3"`` ou ``"both"`` (WAV + MP3 de même nom).
    :param bit_depth: ``"pcm16"``, ``"pcm24"`` (défaut) ou ``"float32"`` pour le WAV.
    :param overwrite: si False (défaut), un suffixe _1, _2... est ajouté si le fichier existe.
    :param progress: fonction ``(fraction 0..1, message)`` appelée pendant le traitement.
    :param cancel:   ``threading.Event`` permettant d'interrompre le rendu.
    :returns: :class:`ExportResult` (chemin réel, durée, fréquence, canaux, niveaux).
    """
    proj = project if isinstance(project, Project) else Project.load(project)
    out = Path(output)
    fmt = (format or out.suffix.lstrip(".") or "wav").lower()
    if fmt not in ("wav", "mp3", "both"):
        raise MixageError(f"Format d'export non pris en charge : {fmt} (wav, mp3 ou both)")
    if fmt in ("wav", "both"):
        out = out.with_suffix(".wav")
    else:
        out = out.with_suffix(".mp3")
    out = _safe_output(proj, out, overwrite)

    def sub(lo, hi):
        return (lambda f, m: progress(lo + (hi - lo) * f, m)) if progress else None

    audio, stats = render_project(proj, library, sub(0.0, 0.85), cancel)
    if progress:
        progress(0.87, f"Écriture de {out.name}")
    others: list[str] = []
    try:
        if fmt == "mp3":
            write_mp3(out, audio, proj.sample_rate, mp3_bitrate, cancel=cancel)
        else:
            write_wav(out, audio, proj.sample_rate, bit_depth)
            if fmt == "both":
                mp3 = _safe_output(proj, out.with_suffix(".mp3"), overwrite)
                if progress:
                    progress(0.93, f"Encodage MP3 {mp3.name}")
                write_mp3(mp3, audio, proj.sample_rate, mp3_bitrate, cancel=cancel)
                others.append(str(mp3))
    except RenderCancelled:
        # export « both » annulé pendant le MP3 : on ne garde pas un WAV isolé
        try:
            out.unlink()
        except OSError:
            pass
        raise
    except MixageError:
        raise
    except OSError as exc:
        raise MixageError(f"Impossible d'écrire le fichier {out.name} : {exc}") from exc

    res = ExportResult(str(out), "mp3" if fmt == "mp3" else "wav", stats.duration, proj.sample_rate,
                       proj.channels, round(stats.peak_db, 2), round(stats.rms_db, 2),
                       round(stats.limiter_reduction_db, 2), others,
                       warnings=list(proj.metadata.get("import_warnings", [])))
    if write_manifest:
        res.manifest_path = _write_mix_manifest(res, proj)
    if progress:
        progress(1.0, "Export terminé")
    log.info("Export : %s (%.2f s)", res.path, res.duration)
    return res


def _write_mix_manifest(res: ExportResult, proj: Project) -> str:
    path = Path(res.path + ".json")
    data = {
        "schema": MIX_SCHEMA,
        "producer": "groupe2.mixage",
        "path": Path(res.path).name,
        "format": res.format,
        "sample_rate": res.sample_rate,
        "channels": res.channels,
        "duration": round(res.duration, 6),
        "peak_dbfs": res.peak_dbfs,
        "rms_dbfs": res.rms_dbfs,
        "other_files": [Path(p).name for p in res.other_paths],
        "project": Path(proj.path).name if proj.path else None,
        "project_name": proj.name,
        "created": datetime.now().isoformat(timespec="seconds"),
    }
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)


def quick_mix(voices: list[str | os.PathLike], output: str | os.PathLike, music: str | os.PathLike | None = None,
              ambiance: str | os.PathLike | None = None, music_db: float = -12.0, ambiance_db: float = -18.0,
              duck: bool = True, sequential_voices: bool = False, format: str | None = None,
              progress: ProgressCallback | None = None, **export_kwargs) -> ExportResult:
    """Mixage « en un appel » : voix + musique bouclée (+ ambiance), ducking, export.

    - ``sequential_voices=False`` : chaque voix sur sa piste à t=0 (voix séparées d'un même enregistrement).
    - ``sequential_voices=True``  : toutes les voix bout à bout sur la piste principale.
    """
    proj = create_project("Mixage rapide")
    lib = AudioLibrary(proj.sample_rate, proj.channels)
    if sequential_voices:
        import_files(proj, list(voices), TrackKind.VOIX_PRINCIPALE, lib)
    else:
        import_group1_tracks(proj, [str(v) for v in voices], lib)
    if music:
        mt = proj.track_by_name(TrackKind.MUSIQUE.label)
        mt.volume_db = music_db
        import_files(proj, [music], mt, lib)
        fit_music_to_voices(proj, mt)
    if ambiance:
        at = proj.track_by_name(TrackKind.AMBIANCE.label)
        at.volume_db = ambiance_db
        import_files(proj, [ambiance], at, lib)
        editing.fit_music_to_voices(proj, at.id, fade_in=2.0, fade_out=2.0)
    proj.tracks = [t for t in proj.tracks if t.clips]
    proj.ducking.enabled = duck
    return mix_project(proj, output, format=format, progress=progress, library=lib, **export_kwargs)
