"""import_episode — 단독(standalone) 수집 번들 → canonical 에피소드 변환.

헤드셋 브라우저의 오프라인 기록(OPFS → Downloads 반출 → USB 복사)을
기존 스키마 에피소드로 변환한다. 프레임 분해는 라이브 recorder 와 동일한
`host.frame_writer.write_frame` 을 사용 — 두 경로의 데이터 동등성 보장.

번들 형식 (xr_client/local_rec.js 반출):
    <episode_id>.pose.a2.jsonl[.gz]   # A2 메시지 (hello/frame/event) — 필수
    <episode_id>.cam.bin              # u32 LE len + (12B 헤더 + JPEG) 반복 — 선택
    <episode_id>.meta.json            # task/카운트/cam_config 등 — 선택
(프리픽스 없는 pose.a2.jsonl / cam.bin / meta.json 도 허용)

클럭: 단일 디바이스 기록이므로 클럭 동기가 불필요 — clock_sync.json 은
method="single_device", offset 0 으로 기록된다 (canonical_schema README
clarification #11).

실행:
    python3 -m tools.import_episode <번들 디렉토리|pose 파일> \
        --out data/episodes [--task pick_and_place] [--operator op01] [--notes ...]
"""

from __future__ import annotations

import argparse
import gzip
import json
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Optional

from canonical_schema import Episode, EpisodeWriter, TASK_LABELS

from host.cam_recorder import mux_cam_packets
from host.frame_writer import write_frame
from host.protocol import CAM_HEADER_SIZE, parse_cam_frame
from host.recorder import _capture_env_commit, _device_model_from_ua

POSE_SUFFIXES = (".pose.a2.jsonl", ".pose.a2.jsonl.gz")
_MAX_CAM_PACKET = 16 * 2 ** 20      # 16MB — 초과 시 프레이밍 desync 로 판정


@dataclass
class Bundle:
    pose: Path
    cam: Optional[Path] = None
    meta: Optional[Path] = None
    episode_id_hint: Optional[str] = None


@dataclass
class ImportResult:
    path: Path
    passed: bool
    frames: int = 0
    events: int = 0
    malformed: int = 0
    cam_report: Optional[dict] = None
    warnings: "list[str]" = field(default_factory=list)
    qc_errors: "list[str]" = field(default_factory=list)


# ── 번들 탐색 ───────────────────────────────────────────────────────────

def _siblings_for(pose: Path) -> Bundle:
    name = pose.name
    for suf in POSE_SUFFIXES:
        if name.endswith(suf):
            prefix = name[: -len(suf)]
            break
    else:
        prefix = ""
    dot = prefix + "." if prefix else ""
    cam = pose.parent / (dot + "cam.bin")
    meta = pose.parent / (dot + "meta.json")
    return Bundle(pose=pose,
                  cam=cam if cam.exists() else None,
                  meta=meta if meta.exists() else None,
                  episode_id_hint=prefix.rstrip(".") or None)


def collect_bundles(path) -> "list[Bundle]":
    """디렉토리(Downloads 평면 덤프 포함) 또는 pose 파일 → 번들 목록."""
    path = Path(path)
    if path.is_file():
        return [_siblings_for(path)]
    if not path.is_dir():
        raise FileNotFoundError(path)
    poses = sorted(p for p in path.iterdir()
                   if any(p.name.endswith(s) for s in POSE_SUFFIXES)
                   or p.name in ("pose.a2.jsonl", "pose.a2.jsonl.gz"))
    return [_siblings_for(p) for p in poses]


# ── 파서 ────────────────────────────────────────────────────────────────

def _iter_jsonl(path: Path, warnings: "list[str]") -> "Iterator[dict]":
    """라인별 파싱 — 절단/손상 라인은 경고 후 스킵 (크래시 내성)."""
    opener = gzip.open if path.name.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as f:
        for i, line in enumerate(f):
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                warnings.append("jsonl line %d unparseable — skipped"
                                % (i + 1))


def iter_cam_packets(path: Path, warnings: "list[str]"
                     ) -> "Iterator[tuple[dict, bytes]]":
    """u32 LE 길이 프리픽스 패킷 스트림 → (meta, jpeg). 절단/desync 내성."""
    with open(path, "rb") as f:
        n = 0
        while True:
            hdr = f.read(4)
            if len(hdr) < 4:
                if hdr:
                    warnings.append("cam.bin truncated length prefix at "
                                    "packet %d — dropped tail" % n)
                return
            (ln,) = struct.unpack("<I", hdr)
            if ln < CAM_HEADER_SIZE or ln > _MAX_CAM_PACKET:
                warnings.append("cam.bin framing desync at packet %d "
                                "(len=%d) — stopped" % (n, ln))
                return
            pkt = f.read(ln)
            if len(pkt) < ln:
                warnings.append("cam.bin truncated packet %d — dropped tail"
                                % n)
                return
            try:
                frame = parse_cam_frame(pkt)
            except ValueError as e:
                warnings.append("cam.bin bad packet %d (%s) — stopped"
                                % (n, e))
                return
            n += 1
            yield ({"seq": frame["seq"], "t_xr_ns": frame["t_xr_ns"],
                    "source": frame["source"]}, frame["jpeg"])


# ── 임포트 본체 ─────────────────────────────────────────────────────────

def _single_device_clock_sync() -> dict:
    return {
        "method": "single_device",
        "sign_convention": "t_host_ns = t_xr_ns - offset_ns",
        "estimates": [],
        "adopted": {"offset_ns": 0, "method": "single_device",
                    "note": "standalone capture — pose 와 카메라가 동일한 "
                            "디바이스 클럭(performance.now 타임라인)을 공유"},
    }


def import_bundle(bundle: Bundle, out_root, task: Optional[str] = None,
                  operator: Optional[str] = None,
                  notes: Optional[str] = None) -> ImportResult:
    warnings: "list[str]" = []
    meta_in: dict = {}
    if bundle.meta is not None:
        try:
            meta_in = json.loads(bundle.meta.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as e:
            warnings.append("meta.json unreadable (%s) — ignored" % e)
    if not meta_in.get("closed", True):
        warnings.append("meta.json closed=false — 크래시/미종료 세션 번들")

    episode_id = (meta_in.get("episode_id") or bundle.episode_id_hint
                  or EpisodeWriter.make_episode_id())
    out_root = Path(out_root)
    if (out_root / episode_id).exists():
        import uuid
        new_id = episode_id + "_imp" + uuid.uuid4().hex[:4]
        warnings.append("episode_id 충돌 — %s 로 변경" % new_id)
        episode_id = new_id

    metadata = {
        "task_label": task or meta_in.get("task_label", "freeform"),
        "device": {"model": "unknown"},
        "capture_env": "%s (standalone import)" % _capture_env_commit(),
        "operator_id": operator or meta_in.get("operator_id", ""),
        "notes": notes or meta_in.get("notes", ""),
        "import_source": str(bundle.pose),
    }
    if meta_in.get("expected_hz"):
        metadata["expected_hz"] = meta_in["expected_hz"]
    if meta_in.get("start_hint"):
        metadata["start_hint"] = meta_in["start_hint"]

    writer = EpisodeWriter(out_root, episode_id=episode_id, metadata=metadata)
    result = ImportResult(path=writer.path, passed=False, warnings=warnings)

    cam_config = meta_in.get("cam_config") or {}
    first_t = last_t = None
    for doc in _iter_jsonl(bundle.pose, warnings):
        mtype = doc.get("type")
        if mtype == "frame":
            errs = write_frame(writer, doc)
            if errs:
                result.malformed += 1
                continue
            result.frames += 1
            t = int(doc["t_xr_ns"])
            first_t = t if first_t is None else first_t
            last_t = t
        elif mtype == "hello":
            # bridge 가 하던 client_hello 개명을 임포터가 수행
            ua = doc.get("ua", "")
            metadata["device"] = {
                "model": _device_model_from_ua(ua), "ua": ua,
                "app_version": doc.get("app_version", "")}
            writer.metadata["device"] = metadata["device"]
            writer.append_event(
                "client_hello", int(doc.get("t_xr_ns") or 0), clock="xr",
                detail={"ua": ua, "app_version": doc.get("app_version", "")},
                source="xr_client")
            result.events += 1
        elif mtype == "event":
            writer.append_event(
                doc.get("name", "unknown"), int(doc.get("t_xr_ns") or 0),
                clock="xr", detail=doc.get("detail", ""), source="xr_client")
            result.events += 1
        elif mtype == "cam_config":
            cam_config = {k: v for k, v in doc.items() if k != "type"}
        # sync_pong 등은 무시

    if result.frames == 0:
        warnings.append("pose 프레임 0건 — 빈 번들 (세션 미진입 기록?)")
    if first_t is not None:
        writer.append_event("episode_start", first_t, clock="xr",
                            detail=metadata["task_label"], source="importer")
        writer.append_event("episode_stop", last_t, clock="xr",
                            detail="imported", source="importer")

    # 카운트 교차 검증 (경고만)
    exp = meta_in.get("counts", {})
    if exp.get("frames") is not None and exp["frames"] != result.frames:
        warnings.append("frame count mismatch: meta=%s imported=%d"
                        % (exp["frames"], result.frames))

    if bundle.cam is not None:
        result.cam_report = mux_cam_packets(
            writer.path, iter_cam_packets(bundle.cam, warnings),
            config=cam_config,
            extra_meta={"pipeline": "standalone_import"})
        if exp.get("cam_packets") is not None and \
                exp["cam_packets"] != result.cam_report["frames"]:
            warnings.append("cam packet count mismatch: meta=%s imported=%d"
                            % (exp["cam_packets"],
                               result.cam_report["frames"]))

    path = writer.finalize(status="completed")
    # 단일 디바이스 — A4 동기 무의미. EpisodeWriter 의 기본(clock_sync 추정
    # 없음 → adopted:null → QC 실패)을 single_device 형식으로 교체.
    (path / "clock_sync.json").write_text(
        json.dumps(_single_device_clock_sync(), indent=2, ensure_ascii=False),
        encoding="utf-8")

    report = Episode.load(path).validate()
    result.path = path
    result.passed = report.passed
    result.qc_errors = report.all_errors()
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="단독 수집 번들 임포터")
    ap.add_argument("bundle", help="번들 디렉토리 또는 pose.a2.jsonl 파일")
    ap.add_argument("--out", default="data/episodes")
    ap.add_argument("--task", choices=TASK_LABELS, default=None)
    ap.add_argument("--operator", default=None)
    ap.add_argument("--notes", default=None)
    args = ap.parse_args(argv)

    bundles = collect_bundles(args.bundle)
    if not bundles:
        print("번들을 찾지 못함: %s (*.pose.a2.jsonl[.gz] 필요)" % args.bundle)
        return 2

    all_passed = True
    for b in bundles:
        print("── import: %s" % b.pose.name)
        r = import_bundle(b, args.out, task=args.task,
                          operator=args.operator, notes=args.notes)
        cam_note = ""
        if r.cam_report:
            cam_note = " cam=%d(seq_lost=%d)" % (r.cam_report["frames"],
                                                 r.cam_report["seq_lost"])
        print("   → %s  QC %s  frames=%d events=%d malformed=%d%s"
              % (r.path.name, "PASSED" if r.passed else "FAILED",
                 r.frames, r.events, r.malformed, cam_note))
        for w in r.warnings:
            print("   ⚠ %s" % w)
        for e in r.qc_errors:
            print("   ✗ %s" % e)
        all_passed = all_passed and r.passed
    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(main())
