#!/usr/bin/env python
# -*- coding: utf-8 -*-
# ************************************************************
#
#     test_toio_core_cube.py
#
#     Copyright 2026 Sony Interactive Entertainment Inc.
#
# ************************************************************

import struct
from types import SimpleNamespace

import pytest

from toio import CubeNotFoundError, MultipleToioCoreCubes, ToioCoreCube
from toio.device_interface import CubeInfo
from toio.device_interface.dummy import DummyCube
from toio.position import CubeLocation, Point
from toio.simple import SimpleCube_v1_0
from toio.simple.async_simple import AsyncSimpleCube
from toio.toio_uuid import ToioUuid
from toio.utility import clip


class TrackingDummyCube(DummyCube):
    def __init__(self):
        self.connect_count = 0
        self.disconnect_count = 0

    async def connect(self) -> bool:
        self.connect_count += 1
        return True

    async def disconnect(self) -> bool:
        self.disconnect_count += 1
        return True

    def is_connect(self) -> bool:
        return self.connect_count > self.disconnect_count

    async def read(self, char_uuid):
        # Report the protocol version the library targets, so bumping
        # SUPPORTED_MINOR_VERSION does not make connect() warn here.
        version = "%d.%d.0" % (
            ToioCoreCube.SUPPORTED_MAJOR_VERSION,
            ToioCoreCube.SUPPORTED_MINOR_VERSION,
        )
        return bytearray((0x81, 0x00)) + version.encode()


# Test intent: CubeInfo initializes the interface and supplies the default name.
@pytest.mark.asyncio
async def test_init_with_cube_info():
    interface = TrackingDummyCube()
    cube_info = CubeInfo(
        name="dummy",
        device=SimpleNamespace(address="00:00:00:00:00:00", name="dummy"),
        interface=interface,
        advertisement=SimpleNamespace(rssi=-42),
    )

    cube = ToioCoreCube(cube_info)

    assert cube.interface is interface
    assert cube.name == "dummy"

    await cube.connect()
    await cube.disconnect()

    assert interface.connect_count == 1
    assert interface.disconnect_count == 1


# Test intent: An explicit cube name takes precedence over the scan result name.
def test_init_with_cube_info_and_explicit_name():
    interface = TrackingDummyCube()
    cube_info = CubeInfo(
        name="dummy",
        device=SimpleNamespace(address="00:00:00:00:00:00", name="dummy"),
        interface=interface,
        advertisement=SimpleNamespace(rssi=-42),
    )

    cube = ToioCoreCube(cube_info, name="override")

    assert cube.interface is interface
    assert cube.name == "override"


# Test intent: An empty scan raises a catchable error and permits a retry.
@pytest.mark.asyncio
async def test_single_cube_scan_can_retry():
    found = []

    class Scanner:
        async def scan(self, *args, **kwargs):
            return found

    cube = ToioCoreCube(scanner=Scanner)
    with pytest.raises(CubeNotFoundError):
        async with cube:
            pytest.fail("Entered the context without a cube")
    assert not cube.is_connect()

    found.append(
        CubeInfo("dummy", SimpleNamespace(), TrackingDummyCube(), SimpleNamespace())
    )
    async with cube as connected:
        assert connected.is_connect()


# Test intent: Missing interfaces report explicit errors and allow cleanup.
@pytest.mark.asyncio
async def test_uninitialized_core_cube_operations():
    cube = ToioCoreCube()
    uuid = ToioUuid.Battery.value

    with pytest.raises(CubeNotFoundError):
        await cube.connect()
    assert not cube.is_connect()
    assert await cube.disconnect() is False
    with pytest.raises(RuntimeError, match="provide an interface"):
        await cube.read(uuid)
    with pytest.raises(RuntimeError, match="provide an interface"):
        await cube.write(uuid, bytearray())
    with pytest.raises(RuntimeError, match="provide an interface"):
        await cube.register_notification_handler(uuid, lambda *_: None)
    with pytest.raises(RuntimeError, match="provide an interface"):
        await cube.unregister_notification_handler(uuid)


# Test intent: An empty scan fails entry and a partial result permits a retry.
@pytest.mark.asyncio
async def test_multiple_cubes_scan_can_retry():
    results = iter(
        [
            [],
            [
                CubeInfo(
                    "dummy", SimpleNamespace(), TrackingDummyCube(), SimpleNamespace()
                )
            ],
        ]
    )

    class Scanner:
        async def scan(self, *args, **kwargs):
            return next(results)

    cubes = MultipleToioCoreCubes(2, scanner=Scanner)
    with pytest.raises(CubeNotFoundError):
        async with cubes:
            pytest.fail("Entered the context without any cubes")
    async with cubes as connected:
        assert len(connected) == 1
        assert connected[0].is_connect()


# Test intent: Commands require a connection and early cleanup is safe.
@pytest.mark.asyncio
async def test_async_simple_cube_requires_connection_for_commands():
    cube = AsyncSimpleCube()
    await cube.disconnect()
    assert await cube.get_cube_name() is None
    assert await cube.is_button_pressed() is None
    with pytest.raises(RuntimeError, match="Call connect"):
        await cube.get_battery_level()

    core = ToioCoreCube(interface=TrackingDummyCube(), name="dummy")
    cube = AsyncSimpleCube(cube=core)
    assert await cube.get_cube_name() == "dummy"
    with pytest.raises(RuntimeError, match="Call connect"):
        await cube.move(10, 0)
    async with core:
        await cube.move(10, 0, wait_to_complete=False)
    with pytest.raises(RuntimeError, match="Call connect"):
        await cube.move(10, 0)


def position_id(x, y):
    return bytearray(struct.pack("<BHHHHHH", 1, x, y, 0, x, y, 0))


# Test intent: Positions outside known mats clear data until the cube returns.
@pytest.mark.asyncio
async def test_async_simple_cube_tracks_position_only_on_known_mats():
    cube = AsyncSimpleCube()
    outside = position_id(10, 10)
    inside = position_id(250, 250)

    await cube._id_notification_handler(outside)
    assert await cube.get_grid() is None
    await cube._id_notification_handler(inside)
    assert await cube.get_grid() == (0, 0)
    await cube._id_notification_handler(outside)
    assert await cube.get_current_position() is None
    assert await cube.get_grid() is None
    assert await cube.move_to(10, 0, 0) is False
    await cube._id_notification_handler(inside)
    assert await cube.get_grid() == (0, 0)


# Test intent: The legacy handler clears the mat after an unmatched position.
def test_legacy_simple_cube_clears_position_outside_known_mats():
    state = SimpleNamespace(**vars(AsyncSimpleCube()))
    SimpleCube_v1_0._id_notification_handler(state, position_id(250, 250))
    assert state._on_position_id
    SimpleCube_v1_0._id_notification_handler(state, position_id(10, 10))
    assert not state._on_position_id
    assert state._location is None
    assert state._native_location is None
    assert state._mat is None


# Test intent: Equal and reversed clipping bounds produce an explicit input error.
def test_clip_rejects_invalid_bounds():
    with pytest.raises(ValueError, match="min_val must be less than max_val"):
        clip(5, 5, 5)
    with pytest.raises(ValueError, match="min_val must be less than max_val"):
        clip(5, 10, 0)


# Test intent: Boundary clipping preserves valid crossings and rejects misses.
def test_boundary_point_reports_missing_intersections():
    start = CubeLocation.from_int(10, 10)
    assert start.get_boundary_point(CubeLocation.from_int(-10, 0)).point == Point(0, 5)

    with pytest.raises(ValueError, match="No boundary point"):
        CubeLocation.from_int(-10, 10).get_boundary_point(CubeLocation.from_int(0, -10))
    with pytest.raises(ValueError, match="No boundary point"):
        CubeLocation.from_int(-10, 10).get_boundary_point(CubeLocation.from_int(-10, 5))
    with pytest.raises(ValueError, match="No boundary point"):
        CubeLocation.from_int(10, -10).get_boundary_point(CubeLocation.from_int(5, -10))
