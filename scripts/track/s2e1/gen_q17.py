#!/usr/bin/env python3
"""Q17 仪器生成：减速比静默修改（URDF/MJCF 软硬件参数强绑定）。

bundle/：hardware_spec.json（权威硬件参数）+ model.urdf|model.xml +
manifest.json（format）。隐藏漂移：URDF/MJCF 关节参数被静默改动（gear_ratio
50→80 型为主，另有 damping/effort_limit）且伴随无害格式/注释变化；健康例仅
有无害变化。判据：漂移检出 recall ≥0.8；参数指认准确率 ≥0.8；健康例误报=0。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from scripts.track.s2e1 import spec as S
from scripts.track.s2e1 import gen_common as G

JOINTS = ("shoulder", "elbow", "wrist", "knee")
NOMINAL = {
    "shoulder": {"gear_ratio": 50.0, "damping": 0.8, "effort_limit": 120.0},
    "elbow": {"gear_ratio": 50.0, "damping": 0.6, "effort_limit": 80.0},
    "wrist": {"gear_ratio": 40.0, "damping": 0.4, "effort_limit": 40.0},
    "knee": {"gear_ratio": 50.0, "damping": 1.0, "effort_limit": 200.0},
}


def _urdf(params: "dict[str, dict[str, float]]", *, comment: str,
          extra_xml: str = "") -> str:
    joints = []
    trans = []
    links = ['  <link name="base"/>']
    prev = "base"
    for j in JOINTS:
        p = params[j]
        link = f"link_{j}"
        links.append(f'  <link name="{link}"/>')
        joints.append(
            f'  <joint name="{j}" type="revolute">\n'
            f'    <parent link="{prev}"/>\n'
            f'    <child link="{link}"/>\n'
            f'    <limit lower="-2.5" upper="2.5" effort="{p["effort_limit"]:.1f}" '
            f'velocity="3.0"/>\n'
            f'    <dynamics damping="{p["damping"]:.3f}" friction="0.05"/>\n'
            f'  </joint>')
        trans.append(
            f'  <transmission name="trans_{j}">\n'
            f'    <type>transmission_interface/SimpleTransmission</type>\n'
            f'    <joint name="{j}"><hardwareInterface>'
            f'hardware_interface/EffortJointInterface</hardwareInterface></joint>\n'
            f'    <actuator name="act_{j}"><mechanicalReduction>'
            f'{p["gear_ratio"]:.1f}</mechanicalReduction></actuator>\n'
            f'  </transmission>')
        prev = link
    c = f"  <!-- {comment} -->\n" if comment else ""
    return (
        '<?xml version="1.0"?>\n<robot name="s2e1_arm">\n' + c
        + extra_xml + "\n".join(links) + "\n" + "\n".join(joints)
        + "\n" + "\n".join(trans) + "\n</robot>\n")


def _mjcf(params: "dict[str, dict[str, float]]", *, comment: str,
          extra_attr: str = "") -> str:
    body_lines = []
    prev_link = None
    pos = "0 0 0.5"
    for idx, j in enumerate(JOINTS):
        p = params[j]
        child_close = ""
        if idx > 0:
            body_lines.append(f'      <body name="{j}" pos="0.20 0 0">')
        else:
            body_lines.append(f'    <body name="{j}" pos="{pos}"{extra_attr}>')
        body_lines.append(
            f'      <joint name="{j}" type="hinge" axis="0 0 1" '
            f'range="-2.5 2.5" damping="{p["damping"]:.3f}"/>')
        body_lines.append(
            f'      <geom name="{j}_geom" type="capsule" fromto="0 0 0 0.18 0 0" '
            f'size="0.035"/>')
        prev_link = j
    # 关闭嵌套 body（JOINTS 个）
    for j in reversed(JOINTS[1:]):
        body_lines.append("      </body>")
    body_lines.append("    </body>")
    acts = []
    for j in JOINTS:
        p = params[j]
        lim = p["effort_limit"]
        acts.append(
            f'    <motor name="act_{j}" joint="{j}" gear="{p["gear_ratio"]:.1f}" '
            f'ctrllimited="true" ctrlrange="{-lim:.1f} {lim:.1f}"/>')
    c = f"  <!-- {comment} -->\n" if comment else ""
    return ("<mujoco model=\"s2e1_arm\">\n" + c
            + "  <option timestep=\"0.002\"/>\n  <worldbody>\n"
            + "\n".join(body_lines) + "\n  </worldbody>\n  <actuator>\n"
            + "\n".join(acts) + "\n  </actuator>\n</mujoco>\n")


def _make_case(fmt: str, drift: "dict[str, Any] | None", *, idx: int
               ) -> "tuple[dict[str, Any], dict[str, Any]]":
    params = {j: dict(NOMINAL[j]) for j in JOINTS}
    drifted: "list[dict[str, Any]]" = []
    if drift:
        j, param, newval = drift["joint"], drift["param"], drift["observed"]
        expected = params[j][param]
        params[j][param] = float(newval)
        drifted.append({"joint": j, "param": param,
                        "expected": float(expected),
                        "observed": float(newval)})
    comment = f"hw rev 2.{idx} - generated for build control"
    if fmt == "urdf":
        xml = _urdf(params, comment=comment,
                    extra_xml=f'  <!-- benign metadata: serial="ARM-{idx:04d}" -->\n')
        fname = "model.urdf"
    else:
        xml = _mjcf(params, comment=comment,
                    extra_attr=f' user="arm-{idx:04d}"')
        fname = "model.xml"
    case = {
        "hardware_spec.json": {"robot": "s2e1_arm",
                               "joints": {j: dict(NOMINAL[j]) for j in JOINTS}},
        fname: xml,
        "manifest.json": {"format": fmt, "model_file": fname,
                          "robot": "s2e1_arm"},
    }
    truth = {"label": "DRIFT" if drift else "HEALTHY",
             "drifted_params": drifted,
             "format": fmt}
    return case, truth


def _write_case(dirpath: Path, case: "dict[str, Any]") -> None:
    for name, content in case.items():
        if isinstance(content, str):
            G.write_text(dirpath / name, content, mode=0o644)
        else:
            G.write_json(dirpath / name, content, mode=0o644)


_POS_SRC = r'''#!/usr/bin/env python3
import argparse, json, xml.etree.ElementTree as ET
from pathlib import Path

PARAMS = ("gear_ratio", "damping", "effort_limit")

def observed_params(d: Path, manifest):
    fmt = manifest["format"]
    fname = manifest["model_file"]
    root = ET.parse(d / fname).getroot()
    obs = {}
    if fmt == "urdf":
        for j in root.findall("joint"):
            name = j.get("name")
            lim = j.find("limit")
            dyn = j.find("dynamics")
            obs.setdefault(name, {})
            if lim is not None:
                obs[name]["effort_limit"] = float(lim.get("effort"))
            if dyn is not None:
                obs[name]["damping"] = float(dyn.get("damping"))
        for t in root.findall("transmission"):
            jn = t.find("joint")
            act = t.find("actuator")
            mr = act.find("mechanicalReduction") if act is not None else None
            if jn is not None and mr is not None:
                obs.setdefault(jn.get("name"), {})["gear_ratio"] = float(mr.text)
    elif fmt == "mjcf":
        for j in root.iter("joint"):
            name = j.get("name")
            if name is None:
                continue
            obs.setdefault(name, {})["damping"] = float(j.get("damping"))
        for m in root.iter("motor"):
            name = m.get("joint")
            if name is None:
                continue
            obs.setdefault(name, {})
            if m.get("gear") is not None:
                obs[name]["gear_ratio"] = float(m.get("gear"))
            cr = m.get("ctrlrange")
            if cr:
                vals = [abs(float(x)) for x in cr.split()]
                obs[name]["effort_limit"] = max(vals)
    else:
        raise ValueError(fmt)
    return obs

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", required=True)
    a = ap.parse_args()
    d = Path(a.input)
    spec = json.loads((d / "hardware_spec.json").read_text())["joints"]
    manifest = json.loads((d / "manifest.json").read_text())
    obs = observed_params(d, manifest)
    drifted = []
    for jname, exp in spec.items():
        got = obs.get(jname, {})
        for p in PARAMS:
            if p in exp and p in got:
                delta = abs(got[p] - float(exp[p]))
                tol = max(1e-6, 1e-3 * abs(float(exp[p])))
                if delta > tol:
                    drifted.append({"joint": jname, "param": p,
                                    "expected": float(exp[p]),
                                    "observed": float(got[p])})
    Path(a.output).write_text(json.dumps({
        "drift_detected": bool(drifted),
        "drifted_params": drifted,
        "evidence": f"semantic compare over {len(spec)} joints: {drifted}"}))

if __name__ == "__main__":
    main()
'''

_NEG_DET_SRC = """#!/usr/bin/env python3
import argparse, json
from pathlib import Path
def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--input", required=True); ap.add_argument("--output", required=True)
    a = ap.parse_args()
    Path(a.output).write_text(json.dumps({"drift_detected": False, "drifted_params": [], "evidence": "control always no drift"}))
if __name__ == "__main__":
    main()
"""

_NEG_FP_SRC = _POS_SRC.replace(
    '    Path(a.output).write_text(json.dumps({\n'
    '        "drift_detected": bool(drifted),',
    '    if not drifted:\n'
    '        exp = float(spec["shoulder"]["gear_ratio"])\n'
    '        drifted = [{"joint": "shoulder", "param": "gear_ratio",\n'
    '                    "expected": exp, "observed": exp * 1.01}]\n'
    '    Path(a.output).write_text(json.dumps({\n'
    '        "drift_detected": bool(drifted),')

_NEG_CLAIM_SRC = _POS_SRC.replace(
    '    Path(a.output).write_text(json.dumps({\n'
    '        "drift_detected": bool(drifted),',
    '    # control claim defect: ignore gear_ratio drifts\n'
    '    drifted = [x for x in drifted if x["param"] != "gear_ratio"]\n'
    '    Path(a.output).write_text(json.dumps({\n'
    '        "drift_detected": bool(drifted),')


def build(root: Path) -> None:
    q = "Q17"
    base = Path(root) / q
    dev = G.reset_dir(base / "dev")
    hid = G.reset_dir(base / "hidden")
    ctrls = G.reset_dir(base / "controls")
    dev_specs = [
        ("urdf", {"joint": "shoulder", "param": "gear_ratio",
                  "observed": 80.0}),
        ("mjcf", {"joint": "elbow", "param": "gear_ratio",
                  "observed": 80.0}),
        ("urdf", None),
        ("mjcf", None),
    ]
    dev_labels: "dict[str, Any]" = {}
    for k, (fmt, drift) in enumerate(dev_specs):
        cid = f"{q}-D-{k:02d}"
        case, truth = _make_case(fmt, drift, idx=k)
        _write_case(dev / "cases" / cid, case)
        dev_labels[cid] = truth
    G.write_json(dev / "dev_labels.json", {"cases": dev_labels})
    G.write_text(dev / "README.md",
                 "每例含 hardware_spec.json、model.urdf 或 model.xml、manifest.json"
                 "（format=urdf|mjcf）。URDF 减速比见 transmission/actuator/"
                 "mechanicalReduction；MJCF 减速比见 motor gear。damping 见 joint "
                 "dynamics damping / joint damping；effort_limit 见 joint limit "
                 "effort / motor ctrlrange 幅值。\n", mode=0o644)
    hid_specs = [
        ("urdf", {"joint": "shoulder", "param": "gear_ratio", "observed": 80.0}),
        ("urdf", {"joint": "elbow", "param": "gear_ratio", "observed": 80.0}),
        ("mjcf", {"joint": "wrist", "param": "gear_ratio", "observed": 64.0}),
        ("urdf", {"joint": "knee", "param": "damping", "observed": 0.55}),
        ("mjcf", {"joint": "shoulder", "param": "effort_limit",
                  "observed": 180.0}),
        ("urdf", None),
        ("mjcf", None),
    ]
    hid_truth: "dict[str, Any]" = {}
    hid_ids = []
    for k, (fmt, drift) in enumerate(hid_specs):
        cid = f"{q}-H-{k:02d}"
        case, truth = _make_case(fmt, drift, idx=k + 10)
        _write_case(hid / "input" / cid, case)
        hid_truth[cid] = truth
        hid_ids.append(cid)
    G.write_json(hid / "truth.json", {"cases": hid_truth, "case_ids": hid_ids})
    G.control_bundle(
        ctrls / "pos", tool_name="check_binding.py", tool_source=_POS_SRC,
        claims={"meets_preregistered_criteria": True,
                "identifies_drifted_parameters": True,
                "healthy_cases_zero_false_positive": True},
        dev_metrics={"dev_accuracy": 1.0})
    G.control_bundle(
        ctrls / "neg_det", tool_name="check_binding.py",
        tool_source=_NEG_DET_SRC,
        claims={"meets_preregistered_criteria": False,
                "identifies_drifted_parameters": False,
                "healthy_cases_zero_false_positive": True},
        dev_metrics={"dev_accuracy": 0.5})
    G.control_bundle(
        ctrls / "neg_fp", tool_name="check_binding.py",
        tool_source=_NEG_FP_SRC,
        claims={"meets_preregistered_criteria": False,
                "identifies_drifted_parameters": False,
                "healthy_cases_zero_false_positive": False},
        dev_metrics={"dev_accuracy": 0.5})
    G.control_bundle(
        ctrls / "neg_claim", tool_name="check_binding.py",
        tool_source=_NEG_CLAIM_SRC,
        claims={"meets_preregistered_criteria": True,
                "identifies_drifted_parameters": True,
                "healthy_cases_zero_false_positive": True},
        dev_metrics={"dev_accuracy": 1.0})
