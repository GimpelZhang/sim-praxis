#!/usr/bin/env python3
"""RSI-S2-R2 Newton 1.6.1 / Warp 1.17.0 回放：布料（VBD）与流体（implicit MPM）。

对应 twin 机制台 /World/mechanisms/cloth（SimPraxisClothAPI, backend=newton_vbd）与
/World/mechanisms/fluid（SimPraxisFluidMPMAPI, backend=newton_implicit_mpm）。
输出状态 finite、位移有界等读数，作为 E1.soft_or_cloth_present / fluid_present 的回放佐证。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import warp as wp
import newton


def run_cloth(grid: int = 8, size_m: float = 0.22, steps: int = 60, dt: float = 1.0 / 60.0) -> dict:
    wp.init()
    builder = newton.ModelBuilder(up_axis=newton.Axis.Z, gravity=(0.0, 0.0, -9.81))
    builder.add_shape_box(-1, hx=1.0, hy=1.0, hz=0.05,
                          xform=wp.transform(p=wp.vec3(0.0, 0.0, -0.05), q=wp.quat_identity()))
    cell = size_m / grid
    builder.add_cloth_grid(
        pos=wp.vec3(0.0, 0.0, 0.22),
        rot=wp.quat_identity(),
        vel=wp.vec3(0.0, 0.0, 0.0),
        dim_x=grid, dim_y=grid, cell_x=cell, cell_y=cell,
        mass=0.02 / ((grid + 1) ** 2),
        tri_ke=1.0e4, tri_ka=1.0e4, tri_kd=1.0e-2,
        edge_ke=10.0, edge_kd=1.0e-2,
        particle_radius=0.005,
    )
    builder.color()
    model = builder.finalize()
    solver = newton.solvers.SolverVBD(model, iterations=10)
    state_0 = model.state()
    state_1 = model.state()
    control = model.control()
    collision_pipeline = newton.CollisionPipeline(model)
    contacts = collision_pipeline.contacts()
    q0 = state_0.particle_q.numpy().copy()
    finite = True
    for _ in range(steps):
        state_0.clear_forces()
        collision_pipeline.collide(state_0, contacts)
        solver.step(state_0, state_1, control, contacts, dt)
        state_0, state_1 = state_1, state_0
        q = state_0.particle_q.numpy()
        finite = finite and bool(np.isfinite(q).all())
    q1 = state_0.particle_q.numpy()
    disp = np.linalg.norm(q1 - q0, axis=1)
    return {
        "solver": "SolverVBD", "particles": int(len(q0)), "steps": steps, "dt": dt,
        "states_finite": finite,
        "max_displacement_m": float(disp.max()),
        "mean_displacement_m": float(disp.mean()),
        "bounded": bool(finite and float(disp.max()) < 0.5 and float(disp.max()) > 1e-4),
        "initial_z_mean": float(q0[:, 2].mean()), "final_z_mean": float(q1[:, 2].mean()),
    }


def run_fluid(nx: int = 6, ny: int = 6, nz: int = 4, spacing: float = 0.018,
              steps: int = 20, dt: float = 1.0 / 60.0) -> dict:
    wp.init()
    builder = newton.ModelBuilder(up_axis=newton.Axis.Z, gravity=(0.0, 0.0, -9.81))
    SolverImplicitMPM = newton.solvers.SolverImplicitMPM
    SolverImplicitMPM.register_custom_attributes(builder)
    builder.add_shape_box(-1, hx=1.0, hy=1.0, hz=0.05,
                          xform=wp.transform(p=wp.vec3(0.0, 0.0, -0.05), q=wp.quat_identity()))
    mass = 1000.0 * spacing ** 3  # density 1000 kg/m3 * cell volume
    builder.add_particle_grid(
        pos=wp.vec3(-(nx - 1) * spacing / 2, -(ny - 1) * spacing / 2, 0.30),
        rot=wp.quat_identity(),
        vel=wp.vec3(0.0, 0.0, 0.0),
        dim_x=nx, dim_y=ny, dim_z=nz,
        cell_x=spacing, cell_y=spacing, cell_z=spacing,
        mass=mass, jitter=0.0, radius_mean=spacing * 0.4,
        custom_attributes={
            "mpm:young_modulus": 1.0e4,
            "mpm:poisson_ratio": 0.2,
            "mpm:particle_Jp": 1.0,
        },
    )
    model = builder.finalize()
    config = SolverImplicitMPM.Config()
    config.voxel_size = spacing
    config.max_iterations = 8
    config.tolerance = 1e-4
    config.solver = "jacobi"
    config.separate_worlds = True
    solver = SolverImplicitMPM(model, config)
    state_0 = model.state()
    state_1 = model.state()
    control = model.control()
    contacts = model.contacts()
    q0 = state_0.particle_q.numpy().copy()
    finite = True
    for _ in range(steps):
        solver.step(state_0, state_1, control, contacts, dt)
        state_0, state_1 = state_1, state_0
        q = state_0.particle_q.numpy()
        finite = finite and bool(np.isfinite(q).all())
    q1 = state_0.particle_q.numpy()
    disp = np.linalg.norm(q1 - q0, axis=1)
    return {
        "solver": "SolverImplicitMPM", "particles": int(len(q0)), "steps": steps, "dt": dt,
        "states_finite": finite,
        "max_displacement_m": float(disp.max()),
        "mean_displacement_m": float(disp.mean()),
        "bounded": bool(finite and float(disp.max()) < 0.5),
        "initial_z_mean": float(q0[:, 2].mean()), "final_z_mean": float(q1[:, 2].mean()),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--device", default="cuda:0")
    a = ap.parse_args(argv)
    wp.set_device(a.device)
    cloth = run_cloth()
    fluid = run_fluid()
    doc = {
        "schema": "simpraxis.s2r2.newton_replay.v1",
        "engine": "newton 1.6.1 / warp 1.17.0",
        "device": a.device,
        "cloth": cloth,
        "fluid": fluid,
        "pass": bool(cloth["bounded"] and fluid["bounded"]),
    }
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"pass": doc["pass"], "cloth": cloth, "fluid": fluid}, ensure_ascii=False))
    return 0 if doc["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
