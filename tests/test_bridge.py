import asyncio
import json

import pytest
import zmq
import zmq.asyncio

from canonical_schema.synthetic import SyntheticSpec
from host.bridge import Bridge
from tools.fake_xr_client import run_fake_client


async def _collect_sub(endpoint: str, out: list, stop: asyncio.Event) -> None:
    ctx = zmq.asyncio.Context.instance()
    sub = ctx.socket(zmq.SUB)
    sub.connect(endpoint)
    sub.setsockopt(zmq.SUBSCRIBE, b"")
    try:
        while not stop.is_set():
            try:
                parts = await asyncio.wait_for(
                    sub.recv_multipart(), timeout=0.2)
            except asyncio.TimeoutError:
                continue
            topic = parts[0].decode()
            if topic == "cam":     # 3-part: [topic, meta_json, jpeg]
                out.append((topic, json.loads(parts[1]), parts[2]))
            else:                  # 2-part: [topic, json]
                out.append((topic, json.loads(parts[1])))
    finally:
        sub.close(0)


@pytest.mark.parametrize("offset_ms", [250.0])
def test_bridge_stamps_routes_and_syncs(ephemeral_cfg, offset_ms):
    """T-A3 전반부: fake client → bridge → ZMQ SUB 로 frame/event/sync 수신,
    t_host_ns 스탬프 및 클럭 오프셋 복원 확인."""

    async def scenario():
        bridge = Bridge(ephemeral_cfg)
        await bridge.start()
        msgs: list = []
        stop = asyncio.Event()
        collector = asyncio.create_task(
            _collect_sub(ephemeral_cfg.zmq_data, msgs, stop))
        await asyncio.sleep(0.3)   # SUB 조인 대기

        url = "ws://127.0.0.1:%d/ws" % bridge.ws_port
        spec = SyntheticSpec(duration_s=2.0, hz=30, seed=1,
                             clock_offset_ns=int(offset_ms * 1e6),
                             hand_loss_windows={"left": [(0.5, 1.0)]})
        stats = await run_fake_client(url, spec)
        await asyncio.sleep(0.5)   # 동기 완료 여유
        stop.set()
        await collector
        await bridge.stop()
        return stats, msgs

    stats, msgs = asyncio.run(scenario())

    frames = [m for t, m in msgs if t == "frame"]
    events = [m for t, m in msgs if t == "event"]
    syncs = [m for t, m in msgs if t == "sync"]

    assert stats["sent"] > 0
    assert len(frames) == stats["sent"], "송신 프레임 전부 PUB 되어야 함"
    # t_host_ns 스탬프
    assert all(isinstance(f.get("t_host_ns"), int) for f in frames)
    # hello → client_hello 이벤트로 변환
    assert any(e.get("name") == "client_hello" for e in events)
    # 손 손실 전이 이벤트 통과
    assert any(e.get("name") == "tracking_lost" for e in events)
    # 클럭 동기: 주입 오프셋 복원 (비대칭 없는 로컬 루프 → 오차 수 ms 이내)
    assert stats["pongs"] >= ephemeral_cfg.sync_n // 2
    assert len(syncs) >= 1
    est = syncs[0]["estimate"]
    assert est["offset_ns"] == pytest.approx(offset_ms * 1e6, abs=5e6)
    # clock_sync 이벤트도 발행 (P5)
    assert any(e.get("name") == "clock_sync" for e in events)


def test_bridge_refuses_second_client(ephemeral_cfg):
    async def scenario():
        import aiohttp
        bridge = Bridge(ephemeral_cfg)
        await bridge.start()
        url = "ws://127.0.0.1:%d/ws" % bridge.ws_port
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(url):
                with pytest.raises(aiohttp.WSServerHandshakeError):
                    await s.ws_connect(url)
        await bridge.stop()

    asyncio.run(scenario())


def test_healthz(ephemeral_cfg):
    async def scenario():
        import aiohttp
        bridge = Bridge(ephemeral_cfg)
        await bridge.start()
        async with aiohttp.ClientSession() as s:
            async with s.get("http://127.0.0.1:%d/healthz"
                             % bridge.ws_port) as r:
                assert r.status == 200
                doc = await r.json()
        await bridge.stop()
        return doc

    doc = asyncio.run(scenario())
    assert doc["client_connected"] is False
    assert doc["cam_connected"] is False


# ── /cam 바이너리 채널 ─────────────────────────────────────────────────


def test_cam_route_publishes_3part_with_host_stamp(ephemeral_cfg):
    from host import protocol

    async def scenario():
        import aiohttp
        bridge = Bridge(ephemeral_cfg)
        await bridge.start()
        msgs: list = []
        stop = asyncio.Event()
        collector = asyncio.create_task(
            _collect_sub(ephemeral_cfg.zmq_data, msgs, stop))
        await asyncio.sleep(0.3)

        url = "ws://127.0.0.1:%d/cam" % bridge.ws_port
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(url) as ws:
                # cam_config TEXT → event 재발행
                await ws.send_str(json.dumps(
                    {"type": "cam_config", "width": 640, "height": 480,
                     "fps": 30, "ts_source": "capture"}))
                for seq in range(5):
                    await ws.send_bytes(protocol.pack_cam_frame(
                        seq, 10 ** 9 + seq * 33_000_000,
                        b"\xff\xd8jpg%d" % seq,
                        source=protocol.CAM_SOURCE_FAKE))
                # 손상 프레임(짧은 버퍼)은 드랍되어야 함
                await ws.send_bytes(b"xx")
                await asyncio.sleep(0.4)
        stop.set()
        await collector
        await bridge.stop()
        return msgs

    msgs = asyncio.run(scenario())
    cams = [m for m in msgs if m[0] == "cam"]
    events = [m[1] for m in msgs if m[0] == "event"]

    assert len(cams) == 5, "손상 프레임 제외 5개"
    for i, (_, meta, jpeg) in enumerate(cams):
        assert meta["seq"] == i
        assert meta["t_xr_ns"] == 10 ** 9 + i * 33_000_000
        assert isinstance(meta["t_host_ns"], int)
        assert meta["n_bytes"] == len(jpeg)
        assert jpeg == b"\xff\xd8jpg%d" % i
    cfg_events = [e for e in events if e.get("name") == "cam_config"]
    assert len(cfg_events) == 1
    assert cfg_events[0]["detail"]["ts_source"] == "capture"


def test_state_topic_republishes_cached_one_shot_info(ephemeral_cfg):
    """hello/camera_probe/cam_config 는 1회성 → bridge 가 state 토픽으로
    주기 재발행해 늦게 시작한 recorder 도 복구 가능해야 함."""

    async def scenario():
        import aiohttp
        bridge = Bridge(ephemeral_cfg)
        await bridge.start()
        # 1회성 정보 주입 (SUB 는 아직 없음 — 유실 상황 재현)
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect("ws://127.0.0.1:%d/ws"
                                    % bridge.ws_port) as ws:
                await ws.send_str(json.dumps(
                    {"type": "hello", "t_xr_ns": 1, "ua": "test-ua",
                     "app_version": "t/1"}))
                await ws.send_str(json.dumps(
                    {"type": "event", "name": "camera_probe", "t_xr_ns": 2,
                     "detail": {"phase": "initial"}}))
            async with s.ws_connect("ws://127.0.0.1:%d/cam"
                                    % bridge.ws_port) as cws:
                await cws.send_str(json.dumps(
                    {"type": "cam_config", "fps": 15, "ts_source": "capture"}))
            await asyncio.sleep(0.3)

            # 이제서야 SUB 조인 (recorder 재시작 시나리오)
            msgs: list = []
            stop = asyncio.Event()
            collector = asyncio.create_task(
                _collect_sub(ephemeral_cfg.zmq_data, msgs, stop))
            await asyncio.sleep(1.6)     # stats 루프 1s + 재발행 주기
            stop.set()
            await collector
        await bridge.stop()
        return msgs

    msgs = asyncio.run(scenario())
    states = [m[1] for m in msgs if m[0] == "state"]
    assert states, "state 토픽 재발행 없음"
    st = states[-1]
    assert st["client_hello"]["detail"]["ua"] == "test-ua"
    assert st["camera_probe"]["detail"]["phase"] == "initial"
    assert st["cam_config"]["fps"] == 15


def test_cam_route_refuses_second_client_pose_independent(ephemeral_cfg):
    async def scenario():
        import aiohttp
        bridge = Bridge(ephemeral_cfg)
        await bridge.start()
        cam_url = "ws://127.0.0.1:%d/cam" % bridge.ws_port
        pose_url = "ws://127.0.0.1:%d/ws" % bridge.ws_port
        async with aiohttp.ClientSession() as s:
            async with s.ws_connect(cam_url):
                # 두 번째 cam 클라이언트 거부
                with pytest.raises(aiohttp.WSServerHandshakeError):
                    await s.ws_connect(cam_url)
                # pose 슬롯은 독립 — cam 연결 중에도 접속 가능
                async with s.ws_connect(pose_url):
                    async with s.get("http://127.0.0.1:%d/healthz"
                                     % bridge.ws_port) as r:
                        doc = await r.json()
                    assert doc["cam_connected"] and doc["client_connected"]
        await bridge.stop()

    asyncio.run(scenario())
