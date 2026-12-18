"""A number on a neighbouring object is not an answer about the selected target."""
import asyncio
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from fairy.duplex import DuplexSession
from fairy.mobile_duplex import MobileCallControl
from tests.test_v19_senses import JPEG

LEFT = [.1, .35, .3, .45]
RIGHT = [.7, .35, .9, .45]


@pytest.mark.parametrize("regions", [[[0, 0, 1, 2]], [LEFT] * 5, [[0, 1, 2]], [[0, 0, False, 1]]])
def test_bounded_label_coordinates(regions):
    with pytest.raises(ValidationError):
        MobileCallControl(type="camera_frame", label_regions=regions)


def test_pointed_label_requires_a_matching_region_in_this_frame(owner_app):
    async def run():
        requests, spoken, seen = [], [], []

        async def send(event):
            if event["type"] == "request_frame":
                requests.append(event)
                await call.handle_json(dict(type="camera_frame", generation=1, id=event["id"], jpeg=JPEG, **frame))

        async def vision(image, words, evidence):
            seen.append(evidence)
            return "清泉牌，净含量 550 毫升。"

        async def deliver(item, *_):
            spoken.append(item["reply"])

        call = DuplexSession(SimpleNamespace(send_json=send), owner_app[0].state.duplex,
                             "topic", dict(owner_chat=True, routing="local_only", call_only=True))
        call.runtime.see = vision
        call._deliver_reply = deliver
        try:
            await call.handle_json(dict(type="camera_mode", generation=1, lens="back", enabled=True, watch="natural"))
            frame = dict(point_x=.2, point_y=.4, volume_labels=["550ml"])
            for extra in [{}, dict(label_regions=[RIGHT]), dict(label_regions=[RIGHT, LEFT]),
                          dict(label_regions=[[.4, .6, .2, .1]]), dict(label_regions=[[0, 0, 1, 1]])]:
                frame.update(extra)
                assert "550" not in await call.scene.read("这瓶水有多少毫升")
            assert requests[-1].get("label_regions")
            frame.update(label_regions=[RIGHT, LEFT], volume_labels=["550ml", "1.5L"])
            assert "1500" in await call.scene.read("容量呢")
            frame.update(label_regions=[LEFT, RIGHT])
            assert "550" in await call.scene.read("这瓶有多少毫升")
            frame.update(point_x=.8)
            await call._turn_body("这瓶水的品牌和容量是什么", "audio", 1)
            assert seen[-1]["point"] == [.8, .4] and requests[-1]["describe"]
            assert "1500" in spoken[-1] and "清泉牌" in spoken[-1] and "550" not in spoken[-1]
            history = call.scene.latest()
            assert history and isinstance(history["at"], (float, int))
            assert "1500" not in str({k:v for k,v in history.items() if k != "at"})
            frame.update(point_x=.2, volume_labels=["550ml"], label_regions=[RIGHT])
            await call._turn_body("这是什么牌子，多少毫升", "audio", 1)
            assert "清泉牌" in spoken[-1] and "550" not in spoken[-1] and "看清" in spoken[-1]
            await call.handle_json(dict(type="camera_mode", generation=2, enabled=False))
            assert not call.scene.latest()
        finally:
            call.close()

    asyncio.run(run())


def test_retry_cannot_lose_original_marker(owner_app):
    async def run():
        requests = []
        async def send(event):
            if event["type"] == "request_frame":
                requests.append(event)
                fields = dict(point_x=.2, point_y=.4) if len(requests) == 1 else dict(volume_labels=["550ml"])
                await call.handle_json(dict(type="camera_frame", generation=1, id=event["id"], jpeg=JPEG, **fields))

        call = DuplexSession(SimpleNamespace(send_json=send), owner_app[0].state.duplex,
                             "topic", dict(owner_chat=True, routing="local_only", call_only=True))
        try:
            await call.handle_json(dict(type="camera_mode", generation=1, lens="back", enabled=True, watch="natural"))
            assert "550" not in await call.scene.read("容量呢")
        finally:
            call.close()
    asyncio.run(run())


def test_front_preview_maps_spoken_sides_once_and_rejects_an_ambiguous_target():
    from fairy.live_senses import _target_labels

    data = MobileCallControl(type="camera_frame", volume_labels=["145ml", "810mL"],
                             label_regions=[LEFT, RIGHT]).model_dump(exclude_none=True)
    assert _target_labels(data, "左边那瓶", mirrored=False) == ["145ml"]
    assert _target_labels(data, "左边那瓶", mirrored=True) == ["810mL"]
    assert _target_labels(data, "右边那瓶", mirrored=True) == ["145ml"]
    assert not _target_labels(data, "左边和右边", mirrored=False)
    assert not _target_labels(data, "我指着的这瓶", mirrored=False)
    data.update(point_x=.2, point_y=.4)
    assert not _target_labels(data, "左边那瓶", mirrored=True)
    assert _target_labels(data, "右边那瓶", mirrored=True) == ["145ml"]
