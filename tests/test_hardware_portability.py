"""Comprehensive hardware portability, fallback, and UX resilience tests for Fogg."""

import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
os.environ.setdefault("FOGG_NO_WAYLAND_VK", "1")


def _load_fogg():
    loader = importlib.machinery.SourceFileLoader("fogg_portability_mod", os.path.join(HERE, "fogg"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    mod._fogg_ensure_all_parts()
    return mod


def _load_module(name, rel_path):
    path = os.path.join(HERE, rel_path)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


fogg = _load_fogg()
stt_srv = _load_module("fogg_stt_server_test", "voice/stt_server.py")
voice_srv = _load_module("fogg_voice_server_test", "voice/server.py")


def _write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _make_fake_sysfs(root, *, cards=(), pci_devs=(), icds=(), ggml_libs=(), ram_gb=16):
    drm_root = os.path.join(root, "sys", "class", "drm")
    pci_root = os.path.join(root, "sys", "bus", "pci", "devices")
    icd_dir = os.path.join(root, "icd.d")
    ggml_dir = os.path.join(root, "ggml")
    meminfo = os.path.join(root, "meminfo")
    os.makedirs(drm_root, exist_ok=True)
    os.makedirs(pci_root, exist_ok=True)
    os.makedirs(icd_dir, exist_ok=True)
    os.makedirs(ggml_dir, exist_ok=True)
    _write_text(meminfo, f"MemTotal:       {ram_gb * 1024 * 1024} kB\n")

    for idx, c in enumerate(cards):
        dev_dir = os.path.join(drm_root, f"card{idx}", "device")
        os.makedirs(dev_dir, exist_ok=True)
        if c.get("vendor"):
            _write_text(os.path.join(dev_dir, "vendor"), c["vendor"] + "\n")
        if c.get("driver"):
            _write_text(os.path.join(dev_dir, "uevent"), f"DRIVER={c['driver']}\n")
        if c.get("runtime_status"):
            _write_text(os.path.join(dev_dir, "power", "runtime_status"), c["runtime_status"] + "\n")
        if c.get("vram_mb"):
            _write_text(os.path.join(dev_dir, "mem_info_vram_total"), str(c["vram_mb"] * 1024 * 1024) + "\n")
        if c.get("gtt_mb"):
            _write_text(os.path.join(dev_dir, "mem_info_gtt_total"), str(c["gtt_mb"] * 1024 * 1024) + "\n")
        if c.get("lmem_mb"):
            _write_text(os.path.join(dev_dir, "lmem_total_bytes"), str(c["lmem_mb"] * 1024 * 1024) + "\n")
        if c.get("compatible"):
            _write_text(os.path.join(dev_dir, "of_node", "compatible"), c["compatible"] + "\n")

    for idx, p in enumerate(pci_devs):
        dev_dir = os.path.join(pci_root, f"0000:0{idx}:00.0")
        os.makedirs(dev_dir, exist_ok=True)
        _write_text(os.path.join(dev_dir, "class"), p.get("class", "0x030200") + "\n")
        if p.get("vendor"):
            _write_text(os.path.join(dev_dir, "vendor"), p["vendor"] + "\n")
        if p.get("driver"):
            _write_text(os.path.join(dev_dir, "uevent"), f"DRIVER={p['driver']}\n")
        if p.get("runtime_status"):
            _write_text(os.path.join(dev_dir, "power", "runtime_status"), p["runtime_status"] + "\n")

    for name, lib_path in icds:
        _write_text(
            os.path.join(icd_dir, name),
            json.dumps({"ICD": {"library_path": lib_path}}),
        )

    for lib in ggml_libs:
        _write_text(os.path.join(ggml_dir, lib), "")

    return {
        "drm_root": drm_root,
        "pci_root": pci_root,
        "vulkan_icd_dirs": (icd_dir,),
        "ggml_dirs": (ggml_dir,),
        "meminfo_path": meminfo,
    }


class TestUniversalGPUDetection(unittest.TestCase):
    def setUp(self):
        fogg.reset_gpu_cache()
        self.tmp = tempfile.TemporaryDirectory(prefix="fogg-gpu-")
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(fogg.reset_gpu_cache)

    def test_profile1_nvidia_turing_blackwell_active(self):
        env = _make_fake_sysfs(
            self.tmp.name,
            cards=[{"vendor": "0x10de", "driver": "nvidia", "runtime_status": "active"}],
            icds=[("nvidia_icd.json", "libGLX_nvidia.so.0")],
            ggml_libs=["libggml-cuda.so", "libggml-vulkan.so"],
            ram_gb=64,
        )
        with mock.patch("shutil.which", side_effect=lambda c: "/usr/bin/nvidia-smi" if c == "nvidia-smi" else None), \
             mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout="24564\n")) as m_run:
            info = fogg.detect_gpu_info(**env)
        self.assertEqual(info["vram_mb"], 24564)
        self.assertEqual(info["vendor"], "nvidia")
        self.assertFalse(info["unified"])
        self.assertTrue(info["nvidia_active"])
        self.assertFalse(info["nvidia_suspended"])
        self.assertFalse(info["software_only"])
        self.assertEqual(info["ggml_backends"], ["cuda", "vulkan"])
        m_run.assert_called_once()

    def test_profile3_hybrid_laptop_d3cold_suspended_never_calls_nvidia_smi(self):
        env = _make_fake_sysfs(
            self.tmp.name,
            cards=[{"vendor": "0x8086", "driver": "i915", "runtime_status": "active"}],
            pci_devs=[{"vendor": "0x10de", "driver": "nvidia", "runtime_status": "suspended", "class": "0x030200"}],
            icds=[("intel_icd.x86_64.json", "/usr/lib/libvulkan_intel.so"), ("nvidia_icd.json", "libGLX_nvidia.so.0")],
            ggml_libs=["libggml-vulkan.so"],
            ram_gb=16,
        )
        with mock.patch("shutil.which", return_value="/usr/bin/nvidia-smi"), \
             mock.patch("subprocess.run", side_effect=AssertionError("nvidia-smi must not wake D3cold dGPU")):
            info = fogg.detect_gpu_info(**env)
        self.assertTrue(info["nvidia_present"])
        self.assertTrue(info["nvidia_suspended"])
        self.assertFalse(info["nvidia_active"])
        # Passively detects Intel iGPU unified memory without touching suspended NVIDIA dGPU.
        self.assertEqual(info["vendor"], "intel")
        self.assertEqual(info["vram_mb"], 8192)
        self.assertTrue(info["unified"])
        self.assertFalse(info["software_only"])

        with mock.patch.object(fogg, "detect_gpu_info", return_value=info):
            self.assertFalse(fogg._has_nvidia_gpu())

    def test_profile4_amd_dgpu_passive_no_nvidia_smi(self):
        env = _make_fake_sysfs(
            self.tmp.name,
            cards=[{"vendor": "0x1002", "driver": "amdgpu", "vram_mb": 24576, "gtt_mb": 32768}],
            icds=[("radeon_icd.x86_64.json", "/usr/lib/libvulkan_radeon.so")],
            ggml_libs=["libggml-vulkan.so"],
            ram_gb=64,
        )
        with mock.patch("shutil.which", return_value="/usr/bin/nvidia-smi"), \
             mock.patch("subprocess.run", side_effect=AssertionError("nvidia-smi must not run on AMD")):
            info = fogg.detect_gpu_info(**env)
        self.assertEqual(info["vram_mb"], 24576)
        self.assertEqual(info["vendor"], "amd")
        self.assertFalse(info["unified"])
        self.assertFalse(info["software_only"])

    def test_profile5_amd_apu_and_strix_halo_gtt_unified_memory(self):
        # 512 MiB UMA carve-out + 64 GiB GTT on 128 GiB Strix Halo
        env = _make_fake_sysfs(
            self.tmp.name,
            cards=[{"vendor": "0x1002", "driver": "amdgpu", "vram_mb": 512, "gtt_mb": 65536}],
            icds=[("radeon_icd.x86_64.json", "/usr/lib/libvulkan_radeon.so")],
            ggml_libs=["libggml-vulkan.so"],
            ram_gb=128,
        )
        with mock.patch("subprocess.run", side_effect=AssertionError("should be purely passive")):
            info = fogg.detect_gpu_info(**env)
        self.assertEqual(info["vendor"], "amd")
        self.assertTrue(info["unified"])
        self.assertGreaterEqual(info["vram_mb"], 65536)
        self.assertFalse(info["software_only"])

    def test_profile6_intel_arc_dgpu_and_gen7_igpu(self):
        with tempfile.TemporaryDirectory() as d_arc:
            env_arc = _make_fake_sysfs(
                d_arc,
                cards=[{"vendor": "0x8086", "driver": "xe", "lmem_mb": 16384}],
                icds=[("intel_icd.x86_64.json", "/usr/lib/libvulkan_intel.so")],
                ram_gb=32,
            )
            with mock.patch("subprocess.run", side_effect=AssertionError("should be purely passive")):
                info_arc = fogg.detect_gpu_info(**env_arc)
            self.assertEqual(info_arc["vendor"], "intel")
            self.assertEqual(info_arc["vram_mb"], 16384)
            self.assertFalse(info_arc["unified"])

        with tempfile.TemporaryDirectory() as d_igpu:
            env_igpu = _make_fake_sysfs(
                d_igpu,
                cards=[{"vendor": "0x8086", "driver": "i915"}],
                icds=[("intel_icd.x86_64.json", "/usr/lib/libvulkan_intel.so")],
                ram_gb=16,
            )
            with mock.patch("subprocess.run", side_effect=AssertionError("should be purely passive")):
                info_igpu = fogg.detect_gpu_info(**env_igpu)
            self.assertEqual(info_igpu["vendor"], "intel")
            self.assertEqual(info_igpu["vram_mb"], 8192)
            self.assertTrue(info_igpu["unified"])

    def test_profile7_legacy_intel_and_vm_llvmpipe_reject_software_icds(self):
        with tempfile.TemporaryDirectory() as d_vm:
            env_vm = _make_fake_sysfs(
                d_vm,
                cards=[{"vendor": "0x1af4", "driver": "virtio_gpu"}],
                icds=[
                    ("lvp_icd.x86_64.json", "/usr/lib/libvulkan_lvp.so"),
                    ("virtio_icd.x86_64.json", "/usr/lib/libvulkan_virtio.so"),
                ],
                ggml_libs=["libggml-cpu-x64.so"],
                ram_gb=16,
            )
            with mock.patch("subprocess.run", side_effect=AssertionError("should not call nvidia-smi in VM")):
                info_vm = fogg.detect_gpu_info(**env_vm)
            self.assertEqual(info_vm["vram_mb"], 0)
            self.assertEqual(info_vm["hw_vulkan_icds"], [])
            self.assertEqual(info_vm["ggml_backends"], [])
            self.assertTrue(info_vm["software_only"])

        with tempfile.TemporaryDirectory() as d_leg:
            env_leg = _make_fake_sysfs(
                d_leg,
                cards=[{"vendor": "0x8086", "driver": "i915"}],
                icds=[("lvp_icd.x86_64.json", "/usr/lib/libvulkan_lvp.so")],
                ram_gb=8,
            )
            info_leg = fogg.detect_gpu_info(**env_leg)
            self.assertEqual(info_leg["vram_mb"], 0)
            self.assertTrue(info_leg["software_only"])

    def test_profile8_aarch64_apple_qualcomm_and_nvidia_gb10_unified(self):
        with tempfile.TemporaryDirectory() as d_asahi:
            env_a = _make_fake_sysfs(
                d_asahi,
                cards=[{"driver": "asahi", "compatible": "apple,t8112"}],
                icds=[("asahi_icd.aarch64.json", "/usr/lib/libvulkan_asahi.so")],
                ram_gb=16,
            )
            info_a = fogg.detect_gpu_info(**env_a)
            self.assertEqual(info_a["vendor"], "apple")
            self.assertTrue(info_a["unified"])
            self.assertEqual(info_a["vram_mb"], 12288)
            self.assertFalse(info_a["software_only"])

        with tempfile.TemporaryDirectory() as d_qcom:
            env_q = _make_fake_sysfs(
                d_qcom,
                cards=[{"driver": "msm", "compatible": "qcom,adreno-x185"}],
                icds=[("freedreno_icd.aarch64.json", "/usr/lib/libvulkan_freedreno.so")],
                ram_gb=16,
            )
            info_q = fogg.detect_gpu_info(**env_q)
            self.assertEqual(info_q["vendor"], "qualcomm")
            self.assertTrue(info_q["unified"])
            self.assertEqual(info_q["vram_mb"], 12288)

        with tempfile.TemporaryDirectory() as d_gb10:
            env_gb10 = _make_fake_sysfs(
                d_gb10,
                cards=[{"vendor": "0x10de", "driver": "nvidia", "runtime_status": "active"}],
                icds=[("nvidia_icd.json", "libGLX_nvidia.so.0")],
                ram_gb=128,
            )
            with mock.patch("shutil.which", return_value="/usr/bin/nvidia-smi"), \
                 mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout="[N/A]\n")):
                info_gb10 = fogg.detect_gpu_info(**env_gb10)
            self.assertEqual(info_gb10["vendor"], "nvidia")
            self.assertTrue(info_gb10["unified"])
            self.assertEqual(info_gb10["vram_mb"], 98304)


class TestSTTAndTTSAccelerationFallbacks(unittest.TestCase):
    def test_no_4_thread_cpu_trap_when_ggml_gpu_backend_missing(self):
        with tempfile.TemporaryDirectory() as mdir:
            for name in ("ggml-base.en.bin", "ggml-large-v3-turbo-q5_0.bin"):
                open(os.path.join(mdir, name), "wb").close()
            with mock.patch.object(fogg, "detect_gpu_vram_mb", return_value=16384), \
                 mock.patch.object(fogg, "has_ggml_gpu_backend", return_value=False), \
                 mock.patch.object(fogg, "_stt_model_dirs", return_value=(mdir,)), \
                 mock.patch("shutil.which", return_value="/usr/bin/whisper-server"):
                ss = fogg.subtitles_settings({"subtitles": {"model": "auto", "gpu": True}})
                self.assertFalse(ss["gpu_ready"])
                self.assertTrue(ss["model"].endswith("ggml-base.en.bin"))
                self.assertGreaterEqual(ss["threads"], 2)
                argv, _ = fogg._stt_server_argv({"subtitles": {"model": "auto", "gpu": True}})
                self.assertIn("--no-gpu", argv)
                self.assertIn("-t", argv)
                self.assertEqual(fogg._effective_stt_interval_ms(ss), 350)

    def test_install_stt_installs_ggml_vulkan_on_gpu_with_hw_icd_or_falls_back_to_cpu_model(self):
        with tempfile.TemporaryDirectory() as home:
            pkgs = []
            has_vk = {"installed": False}
            downloaded = []

            def fake_pkg(pkg, title=""):
                pkgs.append(pkg)
                if pkg == "ggml-vulkan":
                    has_vk["installed"] = True

            def fake_dl(url, dest, label=""):
                downloaded.append(os.path.basename(dest))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                open(dest, "wb").close()

            with mock.patch.dict(os.environ, {"HOME": home}), \
                 mock.patch("shutil.which", return_value="/usr/bin/whisper-server"), \
                 mock.patch.object(fogg, "detect_gpu_vram_mb", return_value=12288), \
                 mock.patch.object(fogg, "has_ggml_gpu_backend", side_effect=lambda **kw: has_vk["installed"]), \
                 mock.patch.object(fogg, "detect_hw_vulkan_icds", return_value=[{"vendor": "amd", "name": "radeon_icd.json", "library": ""}]), \
                 mock.patch.object(fogg, "_install_arch_package", side_effect=fake_pkg), \
                 mock.patch.object(fogg, "_download_file", side_effect=fake_dl), \
                 mock.patch.object(fogg, "_stt_model_dirs", return_value=(os.path.join(home, ".local/share/fogg/models"),)):
                rc = fogg.install_stt({"subtitles": {"model": "auto", "gpu": True}}, start=False)
            self.assertEqual(rc, 0)
            self.assertIn("ggml-vulkan", pkgs)
            self.assertIn("ggml-large-v3-turbo-q5_0.bin", downloaded)

        # If ggml-vulkan install fails/declined, cleanly downloads CPU ggml-base.en.bin.
        with tempfile.TemporaryDirectory() as home:
            downloaded = []

            def fake_dl_cpu(url, dest, label=""):
                downloaded.append(os.path.basename(dest))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                open(dest, "wb").close()

            with mock.patch.dict(os.environ, {"HOME": home}), \
                 mock.patch("shutil.which", return_value="/usr/bin/whisper-server"), \
                 mock.patch.object(fogg, "detect_gpu_vram_mb", return_value=12288), \
                 mock.patch.object(fogg, "has_ggml_gpu_backend", return_value=False), \
                 mock.patch.object(fogg, "detect_hw_vulkan_icds", return_value=[{"vendor": "amd", "name": "radeon_icd.json", "library": ""}]), \
                 mock.patch.object(fogg, "_install_arch_package", side_effect=fogg.Problem("cancelled")), \
                 mock.patch.object(fogg, "_download_file", side_effect=fake_dl_cpu), \
                 mock.patch.object(fogg, "_stt_model_dirs", return_value=(os.path.join(home, ".local/share/fogg/models"),)):
                rc = fogg.install_stt({"subtitles": {"model": "auto", "gpu": True}}, start=False)
            self.assertEqual(rc, 0)
            self.assertIn("ggml-base.en.bin", downloaded)

    def test_unix_userspace_stt_always_uses_cpu_pacing_even_on_gpu_pc(self):
        with mock.patch.object(fogg, "detect_gpu_vram_mb", return_value=24564), \
             mock.patch.object(fogg, "has_ggml_gpu_backend", return_value=True):
            ms = fogg._effective_stt_interval_ms(
                {"interval_ms": 75, "gpu": True, "model": "base.en"},
                endpoint="unix:///run/user/1000/fogg/stt.sock",
            )
        self.assertEqual(ms, 350)

    def test_whisper_supervisor_gpu_failure_retries_with_no_gpu_and_cpu_threads(self):
        seen_argvs = []

        class _FakeProc:
            def __init__(self, rc):
                self._rc = rc
                self.returncode = rc
                self.pid = 4242

            def poll(self):
                return self._rc

            def terminate(self):
                self._rc = 0

            def wait(self, timeout=None):
                return self._rc

        def fake_spawn(argv):
            seen_argvs.append(list(argv))
            if "--no-gpu" not in argv:
                return _FakeProc(134), 19901  # simulated VRAM/CUDA crash
            return _FakeProc(None), 19902

        sup = stt_srv.WhisperServerSupervisor(
            ["/usr/bin/whisper-server", "-m", "/tmp/ggml-base.en.bin"],
            idle_unload_s=0,
            load_timeout_s=5.0,
            poll_interval_s=0.02,
            spawn_fn=fake_spawn,
            health_fn=lambda port: port == 19902,
        )
        sup.start(eager=True)
        try:
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                h = sup.health()
                if h["state"] in ("ready", "error"):
                    break
                time.sleep(0.02)
            h = sup.health()
            self.assertEqual(h["state"], "ready")
            self.assertTrue(h["cpu_fallback"])
            self.assertFalse(h["gpu"])
            self.assertEqual(len(seen_argvs), 2)
            self.assertNotIn("--no-gpu", seen_argvs[0])
            self.assertIn("--no-gpu", seen_argvs[1])
            self.assertIn("-t", seen_argvs[1])
        finally:
            sup.stop()

    def test_kokoro_engine_cuda_failure_falls_back_to_cpu(self):
        devices_tried = []

        class _FakeModel:
            def __init__(self, repo_id=""):
                self.dev = "cpu"

            def to(self, dev):
                devices_tried.append(dev)
                if dev == "cuda":
                    raise RuntimeError("CUDA error: no kernel image is available for execution on the device (sm_52/nvidia-580xx)")
                self.dev = dev
                return self

            def eval(self):
                return self

        class _FakePipe:
            def __init__(self, **kw):
                pass

            def load_voice(self, spk):
                pass

            def __call__(self, text, **kw):
                yield types.SimpleNamespace(audio=[0.0, 0.1])

        fake_torch = types.ModuleType("torch")
        fake_torch.set_grad_enabled = lambda _v: None
        fake_torch.inference_mode = lambda: mock.MagicMock(__enter__=lambda s: None, __exit__=lambda s, *a: None)
        fake_torch.cuda = types.SimpleNamespace(is_available=lambda: True, synchronize=lambda: None, empty_cache=lambda: None)

        fake_kokoro = types.ModuleType("kokoro")
        fake_kokoro.KModel = _FakeModel
        fake_kokoro.KPipeline = _FakePipe

        eng = voice_srv.KokoroVoiceEngine(device="cuda", warmup=True)
        with mock.patch.dict(sys.modules, {"torch": fake_torch, "kokoro": fake_kokoro}), \
             mock.patch.object(voice_srv, "_init_espeak_loader"), \
             mock.patch.object(voice_srv, "_hf_model_cached", return_value=False):
            eng.load()

        self.assertEqual(devices_tried, ["cuda", "cpu"])
        self.assertEqual(eng.device, "cpu")
        self.assertTrue(eng.cpu_fallback)
        self.assertTrue(eng.ready.is_set())
        self.assertEqual(eng.health()["device"], "cpu")
        self.assertTrue(eng.health()["cpu_fallback"])

    def test_voice_worker_supervisor_cuda_crash_retries_cpu(self):
        devices_seen = []

        class _FakeProc:
            def __init__(self, rc):
                self._rc = rc
                self.returncode = rc
                self.pid = 7777

            def poll(self):
                return self._rc

            def terminate(self):
                self._rc = 0

            def wait(self, timeout=None):
                return self._rc

        def fake_spawn(args):
            devices_seen.append(args.device)
            if args.device == "cuda":
                return _FakeProc(-6), 19801  # SIGABRT on legacy CUDA
            return _FakeProc(None), 19802

        args = voice_srv.parse_args(["--backend", "pytorch", "--device", "cuda", "--no-warmup"])
        with mock.patch.object(voice_srv, "resolve_voice_backend", return_value="pytorch"):
            sup = voice_srv.VoiceWorkerSupervisor(
                args,
                idle_unload_s=0,
                load_timeout_s=5.0,
                poll_interval_s=0.02,
                spawn_fn=fake_spawn,
                worker_health_fn=lambda port: (200, {"ready": True, "device": "cpu"}) if port == 19802 else (503, None),
            )
            sup.start(eager=True)
            try:
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    h = sup.health()
                    if h["status"] in ("ready", "error"):
                        break
                    time.sleep(0.02)
                h = sup.health()
                self.assertEqual(h["status"], "ready")
                self.assertEqual(h["device"], "cpu")
                self.assertTrue(h.get("cpu_fallback"))
                self.assertEqual(devices_seen, ["cuda", "cpu"])
            finally:
                sup.stop()

    def test_python_314_clear_error_without_uv(self):
        with tempfile.TemporaryDirectory() as home:
            with mock.patch.dict(os.environ, {"HOME": home}), \
                 mock.patch.object(fogg, "DATA_DIR", os.path.join(home, "data")), \
                 mock.patch.object(fogg, "_find_uv_bin", return_value=None), \
                 mock.patch.object(fogg, "_find_compatible_python", return_value=(None, (3, 14))):
                with self.assertRaises(fogg.Problem) as ctx_stt:
                    fogg.install_userspace_stt()
                self.assertIn("3.14", str(ctx_stt.exception))
                self.assertIn("pacman -S uv", str(ctx_stt.exception))

                with self.assertRaises(fogg.Problem) as ctx_voice:
                    fogg.install_voice({"voice": {"python": os.path.join(home, "v/bin/python")}}, start=False)
                self.assertIn("3.14", str(ctx_voice.exception))
                self.assertIn("pacman -S uv", str(ctx_voice.exception))


class TestWakeWordPortability(unittest.TestCase):
    def test_wake_resolves_q5_0_model_and_reuses_unix_userspace_stt(self):
        with tempfile.TemporaryDirectory() as mdir:
            q5 = os.path.join(mdir, "ggml-large-v3-turbo-q5_0.bin")
            open(q5, "wb").close()
            with mock.patch.object(fogg, "_stt_model_dirs", return_value=(mdir,)), \
                 mock.patch.object(fogg, "aec_device", return_value="@DEFAULT_SOURCE@"), \
                 mock.patch.object(fogg, "output_is_headphones", return_value=False):
                w = fogg.wake_settings({})
            self.assertEqual(w["model"], q5)

            # Zero-sudo unix:// faster-whisper socket is CPU-only -> reused even when idle_unload_s > 0.
            cfg = {"speech": {"idle_unload_s": 300}, "subtitles": {"url": "http://127.0.0.1:8179/inference"}}
            with mock.patch.object(fogg, "_tcp_open", return_value=False), \
                 mock.patch.object(fogg, "_stt_unix_healthy", return_value=True), \
                 mock.patch.object(fogg, "stt_userspace_endpoint_url", return_value="unix:///run/user/1000/fogg/stt.sock"):
                self.assertEqual(fogg.wake_whisper_url(cfg, w), "unix:///run/user/1000/fogg/stt.sock")

    def test_cmd_listen_exits_78_without_crash_loop_when_no_stt_available(self):
        buf = io.StringIO()
        with mock.patch.object(fogg, "wake_whisper_url", return_value=None), \
             mock.patch("shutil.which", return_value=None), \
             mock.patch.object(fogg, "_ensure_wake_userspace_stt", return_value=None), \
             mock.patch("sys.stderr", new=buf):
            rc = fogg.cmd_listen({"wake": {"device": "@DEFAULT_SOURCE@"}}, ["-n"])
        self.assertEqual(rc, 78)
        self.assertIn("fogg subtitles ensure", buf.getvalue())

    def test_cmd_wake_on_uses_on_failure_and_prevent_exit_78(self):
        captured = {}

        def fake_unit(*args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs

        with mock.patch.object(fogg, "_install_and_start_unit", side_effect=fake_unit), \
             mock.patch.object(fogg, "update_config"), \
             mock.patch("sys.stdout", new=io.StringIO()):
            rc = fogg.cmd_wake(["on"], {"wake": {}})
        self.assertEqual(rc, 0)
        self.assertEqual(captured["kwargs"].get("restart_mode"), "on-failure")
        self.assertEqual(captured["kwargs"].get("prevent_exit_status"), 78)


class TestAltGrXWaylandAudioAndOverlayContracts(unittest.TestCase):
    def test_altgr_lua_snippet_and_iso_level3_shift_decoding_and_conflict_check(self):
        from ui import onboarding as ui_onb

        snip = ui_onb.hyprland_lua_binding_snippet()
        self.assertIn('pcall(require, "default.hypr.keyboard")', snip)
        self.assertIn("fogg_hold.long_press = true", snip)
        self.assertIn("fogg_hold.non_consuming = true", snip)
        self.assertIn('"ISO_Level3_Shift"', snip)
        self.assertIn("hl.unbind(_fogg_key)", snip)

        self.assertEqual(fogg.decode_hypr_chord(0, "ISO_Level3_Shift"), ["Right Alt"])
        self.assertEqual(fogg.decode_hypr_chord(8, "ISO_Level3_Shift"), ["Right Alt"])

        conflicts = ui_onb.diagnose_hyprland_dictation_conflicts([
            {"key": "Alt_R", "release": False, "arg": "fogg down", "description": "Fogg: Right Alt"},
            {"key": "ISO_Level3_Shift", "release": False, "arg": "omarchy-dictation start", "description": "Start dictation"},
        ])
        self.assertTrue(any(c["kind"] == "altgr_split_collision" for c in conflicts))

    def test_xwayland_and_wtype_failure_preserve_clipboard_without_dropping_words(self):
        # 1. focused_window preserves xwayland boolean.
        with mock.patch.object(fogg, "_hypr_json", return_value={"class": "steam", "title": "Steam", "address": "0x1", "xwayland": True}):
            win = fogg.focused_window()
        self.assertTrue(win["xwayland"])

        # 2. XWayland window injects via sensitive stdin clipboard + universal paste (skipping wtype).
        calls = []
        pasted = []

        def fake_run(argv, **kw):
            calls.append((list(argv), kw.get("input")))
            return mock.MagicMock(returncode=0, stdout="", stderr="")

        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "sig"}, clear=False), \
             mock.patch.object(fogg, "key_released"), \
             mock.patch.object(fogg, "return_to", return_value={"address": "0x1", "xwayland": True}), \
             mock.patch.object(fogg, "_paste_text_universal", side_effect=lambda t, w=None: (pasted.append((t, w)), True)[1]), \
             mock.patch("subprocess.run", side_effect=fake_run):
            fogg.type_text({}, "Never lose these words", target={"address": "0x1", "xwayland": True})
        self.assertEqual(pasted, [("Never lose these words", {"address": "0x1", "xwayland": True})])
        self.assertEqual(calls, [])

        # 2b. When Hyprland paste is unavailable, XWayland preserves clipboard via stdin (never argv).
        calls.clear()
        with mock.patch.object(fogg, "key_released"), \
             mock.patch.object(fogg, "return_to", return_value={"address": "0x1", "xwayland": True}), \
             mock.patch.object(fogg, "_paste_text_universal", return_value=False), \
             mock.patch("subprocess.run", side_effect=fake_run):
            with self.assertRaises(fogg.Problem) as ctx:
                fogg.type_text({}, "Never lose these words", target={"address": "0x1", "xwayland": True})
        self.assertIn("Copied to clipboard · Ctrl+V", str(ctx.exception))
        self.assertEqual(calls, [(["wl-copy"], b"Never lose these words")])

        # 3. wtype non-zero exit also preserves clipboard after resuming Escape bind.
        calls.clear()

        def fake_wtype_fail(argv, **kw):
            calls.append(list(argv))
            if argv[0] == "wtype":
                return mock.MagicMock(returncode=1, stdout="", stderr="compositor rejected virtual keyboard")
            return mock.MagicMock(returncode=0, stdout="", stderr="")

        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "sig"}, clear=False), \
             mock.patch.object(fogg, "key_released"), \
             mock.patch.object(fogg, "return_to", return_value={"address": "0x2", "xwayland": False}), \
             mock.patch("subprocess.run", side_effect=fake_wtype_fail):
            with self.assertRaises(fogg.Problem) as ctx2:
                fogg.type_text({}, "Saved text")
        self.assertIn("Copied to clipboard · Ctrl+V", str(ctx2.exception))
        self.assertEqual([c[0] for c in calls], ["hyprctl", "wtype", "hyprctl", "wl-copy"])

    def test_multichannel_aec_and_mic_health_guidance(self):
        with tempfile.TemporaryDirectory() as cfg_home:
            fake_sources = "37\tfogg-echo-cancel-source\tPipeWire\tfloat32le 1ch 16000Hz\tRUNNING\n"
            fake_links_apple = (
                "fogg-echo-cancel-monitor:input_FL\n"
                "  |<- alsa_output.platform-sound.HiFi__Speaker__sink:monitor_AUX0\n"
                "  |<- alsa_output.platform-sound.HiFi__Speaker__sink:monitor_AUX2\n"
                "fogg-echo-cancel-monitor:input_FR\n"
                "  |<- alsa_output.platform-sound.HiFi__Speaker__sink:monitor_AUX1\n"
                "  |<- alsa_output.platform-sound.HiFi__Speaker__sink:monitor_AUX3\n"
            )
            with mock.patch("subprocess.run", side_effect=lambda argv, **kw: mock.MagicMock(
                returncode=0, stdout=fake_sources if argv[0] == "pactl" else fake_links_apple
            )):
                st = fogg.aec_status(config_home=cfg_home)
            self.assertTrue(st["aec_active"])
            self.assertTrue(st["stereo_ref"])
            self.assertEqual(st["monitor_channels"], 4)

        with mock.patch("subprocess.run", return_value=mock.MagicMock(returncode=0, stdout="Volume: 0.75 [MUTED]\n", stderr="")):
            self.assertEqual(fogg.mic_health()["state"], "muted")

        with mock.patch("subprocess.run", side_effect=[
            mock.MagicMock(returncode=1, stdout="", stderr="No default source"),
            mock.MagicMock(returncode=0, stdout="12\talsa_output.analog-stereo.monitor\tPipeWire\tIDLE\n", stderr=""),
        ]):
            self.assertEqual(fogg.mic_health()["state"], "missing")

    def test_shader_overlay_service_bar_and_settings_portability_contracts(self):
        with open(os.path.join(HERE, "overlay", "spark.frag"), encoding="utf-8") as fh:
            frag = fh.read()
        self.assertIn("float safeAtan(", frag)
        # No unguarded atan() calls outside safeAtan definition (ignoring comments).
        for idx, line in enumerate(frag.splitlines(), start=1):
            code = line.split("//", 1)[0]
            if "atan(" in code and "safeAtan(" not in code:
                self.assertIn("abs(x) + abs(y)", code, f"Unguarded atan at spark.frag:{idx}")
        self.assertNotIn("pow(u.x + 0.34, 2.0)", frag)
        self.assertNotIn("pow(1.0 - z, 3.0)", frag)

        with open(os.path.join(HERE, "overlay", "SparkOverlay.qml"), encoding="utf-8") as fh:
            ov = fh.read()
        self.assertIn("property bool reduceMotion: false", ov)
        self.assertIn("property bool softwareRender:", ov)
        self.assertIn("Math.min(availW,", ov)
        self.assertIn("Math.min(availH,", ov)
        self.assertNotIn("voxtype-audio-bridge", ov)

        with open(os.path.join(HERE, "Service.qml"), encoding="utf-8") as fh:
            svc = fh.read()
        self.assertIn("reduceMotion: Style.reduceMotion", svc)

        with open(os.path.join(HERE, "BarWidget.qml"), encoding="utf-8") as fh:
            bar = fh.read()
        self.assertNotIn("Qt.darker(popupForeground", bar)
        self.assertIn("Qt.rgba(popupForeground.r, popupForeground.g, popupForeground.b", bar)

        with open(os.path.join(HERE, "ui", "settings.py"), encoding="utf-8") as fh:
            settings_src = fh.read()
        self.assertIn('overlay_send({"state": "ping"})', settings_src)
        self.assertIn("Running (Omarchy shell plugin)", settings_src)
        self.assertIn("Standalone overlay only", settings_src)

        with open(os.path.join(HERE, "pipewire", "99-fogg-echo-cancel.conf"), encoding="utf-8") as fh:
            pw_conf = fh.read()
        self.assertIn("channelmix.normalize = true", pw_conf)
        self.assertIn("node.dont-remix = false", pw_conf)

    def test_first_press_calm_warmup_and_unconfigured_provider_guidance(self):
        self.assertTrue(fogg._is_stt_warmup_message("Preparing local Whisper… (35%)"))
        self.assertTrue(fogg._is_stt_warmup_message("Starting local Whisper — try again in a moment"))
        self.assertFalse(fogg._is_stt_warmup_message("Could not open microphone"))

        # Unconfigured AI provider emits friendly Settings > Model + Left Alt dictation message.
        shown = []
        with mock.patch.object(fogg, "decide", return_value=([], {"model_error": "Claude CLI is not logged in"})), \
             mock.patch.object(fogg, "recent_exchanges", return_value=""), \
             mock.patch.object(fogg, "log_event"), \
             mock.patch.object(fogg, "overlay", side_effect=lambda state, **kw: shown.append((state, kw.get("text", "")))):
            fogg.handle({}, "open firefox", dry=False, window={"class": "", "title": "", "address": ""})
        self.assertTrue(shown)
        self.assertIn("Settings › Model", shown[-1][1])
        self.assertIn("Left Alt dictation works now", shown[-1][1])

        # cmd_overlay sets FOGG_SOFTWARE_RENDER=1 automatically on software_only/VM GPUs.
        env_seen = {}

        def fake_execvp(cmd, argv):
            env_seen["LIBGL_ALWAYS_SOFTWARE"] = os.environ.get("LIBGL_ALWAYS_SOFTWARE")
            env_seen["FOGG_SOFTWARE_RENDER"] = os.environ.get("FOGG_SOFTWARE_RENDER")
            raise SystemExit(0)

        with mock.patch.object(fogg, "overlay_claim", return_value=True), \
             mock.patch.object(fogg, "find_quickshell_bin", return_value="/usr/bin/qs"), \
             mock.patch.object(fogg, "load_config", return_value={"overlay": {"software": False}}), \
             mock.patch.object(fogg, "detect_gpu_info", return_value={"software_only": True}), \
             mock.patch.dict(os.environ, {}, clear=False), \
             mock.patch("os.execvp", side_effect=fake_execvp):
            os.environ.pop("LIBGL_ALWAYS_SOFTWARE", None)
            os.environ.pop("FOGG_SOFTWARE_RENDER", None)
            with self.assertRaises(SystemExit):
                fogg.cmd_overlay()
        self.assertEqual(env_seen["LIBGL_ALWAYS_SOFTWARE"], "1")
        self.assertEqual(env_seen["FOGG_SOFTWARE_RENDER"], "1")


if __name__ == "__main__":
    unittest.main()
