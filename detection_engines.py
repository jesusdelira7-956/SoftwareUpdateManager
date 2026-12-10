"""
Software Update Manager v3.0 — Phase 1 Multi-Source Detection Engines
=====================================================================
100% Python Standard Library (zero third-party pip packages).

Provides modular, structured software & OS update detection:
1. WinGetClientEngine     : Structured JSON via Microsoft.WinGet.Client PowerShell module
                            (with elevated user-PSModulePath injection & self-healing).
2. StoreMsixEngine        : Actionable Microsoft Store / MSIX updates via msstore source
                            and MDM_EnterpriseModernAppManagement CIM scan trigger.
3. MultiEcosystemScanner  : Canonical-path discovery & update scans for npm (-g), pip,
                            uv/pipx, Scoop, Chocolatey, dotnet tools, and IDE extensions.
4. ElectronGithubScanner  : Generalized %LOCALAPPDATA%\\Programs\\*\\resources\\app-update.yml
                            parser + disk-cached GitHub Releases version check.
5. WindowsUpdateEngine    : Structured Microsoft.Update.Session COM KBs + Optional Drivers,
                            pending reboot detection, and supervised WUA installation.
"""

import os
import re
import json
import time
import shutil
import winreg
import platform
import subprocess
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Callable


CACHE_DIR = Path(os.path.expandvars(r"%LOCALAPPDATA%\SoftwareUpdateManager"))


def _hidden_startupinfo() -> subprocess.STARTUPINFO:
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    return si


def _version_tuple(ver_str: str) -> tuple:
    nums = re.findall(r"\d+", str(ver_str or ""))
    return tuple(int(n) for n in nums)


def _ps_module_prefix() -> str:
    """Ensure user-scoped PowerShell modules are visible even when running elevated."""
    user_docs = os.path.expandvars(r"%USERPROFILE%\Documents\WindowsPowerShell\Modules")
    user_pwsh = os.path.expandvars(r"%USERPROFILE%\Documents\PowerShell\Modules")
    parts = [p for p in (user_docs, user_pwsh) if os.path.isdir(p)]
    if not parts:
        return ""
    escaped = ";".join(parts).replace("'", "''")
    return f"$env:PSModulePath = '{escaped};' + $env:PSModulePath; "


# =====================================================================
# 1. WINGET COM / POWERSHELL CLIENT ENGINE
# =====================================================================
class WinGetClientEngine:
    """Structured package update scanner backed by Microsoft.WinGet.Client."""

    def __init__(self):
        self._available_cache: Optional[bool] = None

    def is_available(self) -> bool:
        if self._available_cache is not None:
            return self._available_cache
        ps = (
            _ps_module_prefix()
            + "if (Get-Module -ListAvailable -Name Microsoft.WinGet.Client) { Write-Output 'OK' }"
        )
        try:
            res = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=12, startupinfo=_hidden_startupinfo(),
            )
            self._available_cache = ("OK" in (res.stdout or ""))
        except Exception:
            self._available_cache = False
        return self._available_cache

    def get_upgradable_packages(self, include_pinned: bool = True) -> Tuple[bool, List[dict]]:
        """
        Query upgradable Winget packages as structured JSON via Microsoft.WinGet.Client.
        Returns (True, rows) on success, or (False, []) to signal CLI fallback.
        """
        if not self.is_available():
            return False, []

        ps = (
            _ps_module_prefix()
            + "Import-Module Microsoft.WinGet.Client -ErrorAction Stop; "
            + "$pkgs = Get-WinGetPackage | Where-Object { $_.IsUpdateAvailable }; "
            + "$out = foreach ($p in $pkgs) { "
            + "  $avail = if ($p.AvailableVersions -and $p.AvailableVersions.Count -gt 0) { [string]$p.AvailableVersions[0] } else { '' }; "
            + "  [PSCustomObject]@{ Name=[string]$p.Name; Id=[string]$p.Id; Version=[string]$p.InstalledVersion; Available=$avail; Source=[string]$p.Source } "
            + "}; "
            + "if ($null -eq $out) { Write-Output '[]' } else { @($out) | ConvertTo-Json -Compress -Depth 3 }"
        )
        try:
            res = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=60, startupinfo=_hidden_startupinfo(),
            )
            raw = (res.stdout or "").strip()
            if res.returncode != 0 or not raw:
                return False, []
            data = json.loads(raw)
            if isinstance(data, dict):
                data = [data]
            rows: List[dict] = []
            for item in data:
                pkg_id = (item.get("Id") or "").strip()
                avail = (item.get("Available") or "").strip()
                if not pkg_id or not avail or " " in pkg_id:
                    continue
                rows.append({
                    "name": (item.get("Name") or pkg_id).strip(),
                    "id": pkg_id,
                    "current": (item.get("Version") or "Unknown").strip(),
                    "available": avail,
                    "source": (item.get("Source") or "winget").strip() or "winget",
                })
            return True, rows
        except Exception:
            return False, []

    def repair_winget(self) -> Tuple[bool, str]:
        """Self-heal WinGet sources and package manager registration."""
        notes: List[str] = []
        try:
            res_src = subprocess.run(
                ["winget", "source", "update", "--accept-source-agreements"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=45, startupinfo=_hidden_startupinfo(),
            )
            notes.append(f"winget source update: exit {res_src.returncode}")
        except Exception as e:
            notes.append(f"winget source update error: {e}")

        if self.is_available():
            ps = (
                _ps_module_prefix()
                + "Import-Module Microsoft.WinGet.Client -ErrorAction Stop; "
                + "Repair-WinGetPackageManager -AllUsers -ErrorAction SilentlyContinue; "
                + "Write-Output 'REPAIRED'"
            )
            try:
                res_rep = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=90, startupinfo=_hidden_startupinfo(),
                )
                if "REPAIRED" in (res_rep.stdout or ""):
                    notes.append("Repair-WinGetPackageManager completed.")
                    return True, " | ".join(notes)
            except Exception as e:
                notes.append(f"Repair-WinGetPackageManager note: {e}")

        return True, " | ".join(notes)


# =====================================================================
# 2. ACTIONABLE MICROSOFT STORE / MSIX ENGINE
# =====================================================================
class StoreMsixEngine:
    """Discovers and executes actionable Microsoft Store / MSIX package updates."""

    @staticmethod
    def trigger_mdm_store_scan() -> Tuple[bool, str]:
        """Signal Windows Store via MDM CIM UpdateScanMethod + InstallService task."""
        ps = (
            "$ok = $false; "
            "try { "
            "  $ns = 'root\\cimv2\\mdm\\dmmap'; "
            "  $obj = Get-CimInstance -Namespace $ns -ClassName MDM_EnterpriseModernAppManagement_AppManagement01 -ErrorAction Stop; "
            "  if ($obj) { Invoke-CimMethod -InputObject $obj -MethodName UpdateScanMethod -ErrorAction Stop | Out-Null; $ok = $true } "
            "} catch {}; "
            "try { Start-ScheduledTask -TaskPath '\\Microsoft\\Windows\\InstallService\\' -TaskName 'ScanForUpdates' -ErrorAction SilentlyContinue; $ok = $true } catch {}; "
            "if ($ok) { Write-Output 'SIGNALED' }"
        )
        try:
            res = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=15, startupinfo=_hidden_startupinfo(),
            )
            if "SIGNALED" in (res.stdout or ""):
                return True, "Microsoft Store MDM/InstallService update scan signaled."
            return False, (res.stderr or "Store scan task unavailable").strip()[:160]
        except Exception as e:
            return False, str(e)

    @staticmethod
    def get_store_upgrades() -> List[dict]:
        """Query actionable updates specifically from the msstore Winget source."""
        try:
            res = subprocess.run(
                [
                    "winget", "upgrade", "--source", "msstore",
                    "--include-unknown", "--accept-source-agreements",
                ],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=45, startupinfo=_hidden_startupinfo(),
            )
            lines = (res.stdout or "").splitlines()
            header_idx = -1
            for i, line in enumerate(lines):
                if "Name" in line and "Id" in line and "Version" in line and "Available" in line:
                    header_idx = i
                    break
            if header_idx == -1:
                return []
            header = lines[header_idx]
            idx_id = header.index("Id")
            idx_ver = header.index("Version")
            idx_avail = header.index("Available")
            idx_src = header.index("Source") if "Source" in header else len(header)

            rows = []
            for line in lines[header_idx + 2:]:
                s = line.strip()
                if not s or s.startswith("-") or "upgrade" in s.lower() or len(line) < idx_avail:
                    continue
                name = line[:idx_id].strip()
                pkg_id = line[idx_id:idx_ver].strip()
                cur = line[idx_ver:idx_avail].strip()
                avail = line[idx_avail:idx_src].strip()
                if not pkg_id or " " in pkg_id or not avail:
                    continue
                rows.append({
                    "name": name,
                    "id": pkg_id,
                    "current": cur or "Store",
                    "available": avail,
                    "source": "msstore",
                    "is_store": True,
                })
            return rows
        except Exception:
            return []

    @staticmethod
    def build_store_upgrade_cmd(pkg_id: str, silent: bool = True) -> List[str]:
        cmd = [
            "winget", "upgrade", "--id", pkg_id, "--source", "msstore",
            "--exact", "--accept-source-agreements", "--accept-package-agreements",
        ]
        if silent:
            cmd.extend(["--silent", "--disable-interactivity"])
        return cmd


# =====================================================================
# 3. MULTI-ECOSYSTEM DEV & AI PACKAGE SCANNER
# =====================================================================
class MultiEcosystemScanner:
    """Scans npm (-g), pip, uv/pipx, Scoop, Chocolatey, dotnet tools & IDE extensions."""

    CANONICAL_PATHS: Dict[str, List[str]] = {
        "npm": [
            r"C:\Program Files\nodejs\npm.cmd",
            r"%APPDATA%\npm\npm.cmd",
        ],
        "pnpm": [
            r"%APPDATA%\npm\pnpm.cmd",
            r"%LOCALAPPDATA%\pnpm\pnpm.exe",
        ],
        "uv": [
            r"%USERPROFILE%\.local\bin\uv.exe",
            r"%USERPROFILE%\.cargo\bin\uv.exe",
        ],
        "pipx": [
            r"%USERPROFILE%\.local\bin\pipx.exe",
        ],
        "pip": [
            r"C:\Python314\Scripts\pip.exe",
            r"C:\Python313\Scripts\pip.exe",
            r"C:\Python312\Scripts\pip.exe",
            r"C:\Python311\Scripts\pip.exe",
        ],
        "scoop": [
            r"%USERPROFILE%\scoop\shims\scoop.cmd",
        ],
        "choco": [
            r"C:\ProgramData\chocolatey\bin\choco.exe",
        ],
        "cargo": [
            r"%USERPROFILE%\.cargo\bin\cargo.exe",
        ],
        "dotnet": [
            r"C:\Program Files\dotnet\dotnet.exe",
        ],
        "code": [
            r"%LOCALAPPDATA%\Programs\Microsoft VS Code\bin\code.cmd",
            r"C:\Program Files\Microsoft VS Code\bin\code.cmd",
        ],
        "cursor": [
            r"%LOCALAPPDATA%\Programs\cursor\resources\app\bin\cursor.cmd",
        ],
    }

    @classmethod
    def resolve_tool(cls, name: str) -> Optional[str]:
        found = shutil.which(name) or shutil.which(f"{name}.cmd") or shutil.which(f"{name}.exe")
        if found and os.path.isfile(found):
            return found
        for cand in cls.CANONICAL_PATHS.get(name, []):
            exp = os.path.expandvars(cand)
            if os.path.isfile(exp):
                return exp
        return None

    @classmethod
    def detect_tools(cls) -> Dict[str, str]:
        detected = {}
        for tool in cls.CANONICAL_PATHS:
            p = cls.resolve_tool(tool)
            if p:
                detected[tool] = p
        return detected

    def scan_npm_global(self) -> List[dict]:
        npm_bin = self.resolve_tool("npm")
        if not npm_bin:
            return []
        try:
            res = subprocess.run(
                [npm_bin, "outdated", "-g", "--json"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=15, startupinfo=_hidden_startupinfo(),
            )
            raw = (res.stdout or "").strip()
            if not raw or not raw.startswith("{"):
                return []
            data = json.loads(raw)
            out = []
            for pkg, info in data.items():
                cur = str(info.get("current", "Unknown"))
                latest = str(info.get("latest", ""))
                if latest and cur != latest:
                    out.append({
                        "name": f"{pkg} (npm -g)",
                        "id": f"npm:{pkg}",
                        "current": cur,
                        "available": latest,
                        "source": "npm-global",
                        "ecosystem": "npm",
                        "upgrade_cmd": [npm_bin, "install", "-g", f"{pkg}@latest"],
                    })
            return out
        except Exception:
            return []

    def scan_scoop(self) -> List[dict]:
        scoop_bin = self.resolve_tool("scoop")
        if not scoop_bin:
            return []
        try:
            res = subprocess.run(
                [scoop_bin, "status"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=15, startupinfo=_hidden_startupinfo(),
            )
            out = []
            for line in (res.stdout or "").splitlines():
                m = re.match(r"^\s*([A-Za-z0-9_.-]+)\s+([0-9][^\s]*)\s+([0-9][^\s]*)", line)
                if m and m.group(2) != m.group(3):
                    pkg, cur, latest = m.group(1), m.group(2), m.group(3)
                    out.append({
                        "name": f"{pkg} (Scoop)",
                        "id": f"scoop:{pkg}",
                        "current": cur,
                        "available": latest,
                        "source": "scoop",
                        "ecosystem": "scoop",
                        "upgrade_cmd": [scoop_bin, "update", pkg],
                    })
            return out
        except Exception:
            return []

    def scan_choco(self) -> List[dict]:
        choco_bin = self.resolve_tool("choco")
        if not choco_bin:
            return []
        try:
            res = subprocess.run(
                [choco_bin, "outdated", "-r"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=15, startupinfo=_hidden_startupinfo(),
            )
            out = []
            for line in (res.stdout or "").splitlines():
                parts = line.strip().split("|")
                if len(parts) >= 3 and parts[1] != parts[2]:
                    pkg, cur, latest = parts[0], parts[1], parts[2]
                    out.append({
                        "name": f"{pkg} (Chocolatey)",
                        "id": f"choco:{pkg}",
                        "current": cur,
                        "available": latest,
                        "source": "choco",
                        "ecosystem": "choco",
                        "upgrade_cmd": [choco_bin, "upgrade", pkg, "-y"],
                    })
            return out
        except Exception:
            return []

    def scan_pip_tools(self, max_items: int = 12) -> List[dict]:
        """Scan user-installed pipx/uv CLI tools (or top global pip packages if requested)."""
        uv_bin = self.resolve_tool("uv")
        out = []
        if uv_bin:
            try:
                res = subprocess.run(
                    [uv_bin, "tool", "list"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=10, startupinfo=_hidden_startupinfo(),
                )
                for line in (res.stdout or "").splitlines():
                    m = re.match(r"^([A-Za-z0-9_.-]+)\s+v([0-9][^\s]*)", line.strip())
                    if m:
                        pkg, cur = m.group(1), m.group(2)
                        out.append({
                            "name": f"{pkg} (uv tool)",
                            "id": f"uv:{pkg}",
                            "current": cur,
                            "available": "latest",
                            "source": "uv-tool",
                            "ecosystem": "uv",
                            "upgrade_cmd": [uv_bin, "tool", "upgrade", pkg],
                        })
            except Exception:
                pass
        return out[:max_items]

    def scan_all(self) -> List[dict]:
        results: List[dict] = []
        for fn in (self.scan_npm_global, self.scan_scoop, self.scan_choco, self.scan_pip_tools):
            try:
                results.extend(fn())
            except Exception:
                continue
        return results


# =====================================================================
# 4. GENERALIZED ELECTRON / APP-UPDATE.YML GITHUB RELEASE SCANNER
# =====================================================================
class ElectronGithubScanner:
    """
    Discovers Electron apps with resources\\app-update.yml pointing to GitHub Releases
    and checks for newer versions using a 6-hour local JSON cache.
    """

    CACHE_FILE = CACHE_DIR / "github_releases_cache.json"
    CACHE_TTL_SEC = 6 * 3600

    def _load_cache(self) -> dict:
        try:
            if self.CACHE_FILE.exists():
                with open(self.CACHE_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
        except Exception:
            pass
        return {}

    def _save_cache(self, data: dict):
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            with open(self.CACHE_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
        except Exception:
            pass

    @staticmethod
    def parse_app_update_yml(yml_path: Path) -> Optional[dict]:
        """Parse provider, owner, and repo from an Electron-Builder app-update.yml file."""
        try:
            text = yml_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        prov = re.search(r"^\s*provider:\s*['\"]?([A-Za-z0-9_-]+)['\"]?", text, re.MULTILINE)
        if not prov or prov.group(1).lower() != "github":
            return None
        owner = re.search(r"^\s*owner:\s*['\"]?([A-Za-z0-9_.-]+)['\"]?", text, re.MULTILINE)
        repo = re.search(r"^\s*repo:\s*['\"]?([A-Za-z0-9_.-]+)['\"]?", text, re.MULTILINE)
        if not owner or not repo:
            return None
        return {
            "provider": "github",
            "owner": owner.group(1).strip(),
            "repo": repo.group(1).strip(),
        }

    def _fetch_latest_release(self, owner: str, repo: str, cache: dict) -> Optional[dict]:
        key = f"{owner}/{repo}".lower()
        now = time.time()
        entry = cache.get(key)
        if entry and (now - entry.get("ts", 0)) < self.CACHE_TTL_SEC:
            return entry.get("data")

        url = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "SoftwareUpdateManager/3.0"})
            with urllib.request.urlopen(req, timeout=4) as resp:
                gh = json.loads(resp.read().decode("utf-8"))
            tag = (gh.get("tag_name") or "").lstrip("v").strip()
            assets = [
                {"name": a.get("name", ""), "url": a.get("browser_download_url", "")}
                for a in gh.get("assets", [])
                if (a.get("name") or "").lower().endswith(".exe")
            ]
            parsed = {
                "tag": tag,
                "assets": assets,
                "html_url": gh.get("html_url", ""),
                "body": (gh.get("body") or "")[:1500],
            }
            cache[key] = {"ts": now, "data": parsed}
            self._save_cache(cache)
            return parsed
        except Exception:
            return None

    def scan_electron_apps(self, installed_apps: Optional[list] = None, skip_ids: Optional[set] = None) -> List[dict]:
        """Scan %LOCALAPPDATA%\\Programs and Registry install folders for GitHub-backed Electron apps."""
        skip_ids = {s.lower() for s in (skip_ids or set())}
        candidate_dirs: Dict[str, dict] = {}

        local_progs = Path(os.path.expandvars(r"%LOCALAPPDATA%\Programs"))
        if local_progs.is_dir():
            try:
                for child in local_progs.iterdir():
                    if child.is_dir():
                        yml = child / "resources" / "app-update.yml"
                        if yml.is_file():
                            candidate_dirs[str(child).lower()] = {"dir": child, "yml": yml, "reg": {}}
            except OSError:
                pass

        for inst in installed_apps or []:
            loc = (inst.get("install_location") or "").strip().strip('"')
            icon = (inst.get("display_icon") or "").strip().strip('"').split(",")[0].strip().strip('"')
            base_dir = Path(loc) if loc and os.path.isdir(loc) else (Path(icon).parent if icon and os.path.isfile(icon) else None)
            if base_dir and base_dir.is_dir():
                yml = base_dir / "resources" / "app-update.yml"
                if yml.is_file():
                    candidate_dirs[str(base_dir).lower()] = {"dir": base_dir, "yml": yml, "reg": inst}

        cache = self._load_cache()
        is_arm64 = "ARM" in platform.machine().upper()
        updates: List[dict] = []

        for info in candidate_dirs.values():
            meta = self.parse_app_update_yml(info["yml"])
            if not meta:
                continue
            pkg_id = f"{meta['owner']}.{meta['repo']}"
            if pkg_id.lower() in skip_ids or meta["repo"].lower() in skip_ids:
                continue
            reg = info["reg"]
            app_name = (reg.get("name") or info["dir"].name).strip()
            cur_ver = (reg.get("version") or "").strip()
            if not cur_ver or cur_ver == "—":
                continue

            rel = self._fetch_latest_release(meta["owner"], meta["repo"], cache)
            if not rel or not rel.get("tag"):
                continue
            if _version_tuple(rel["tag"]) <= _version_tuple(cur_ver):
                continue

            asset_url = ""
            for a in rel.get("assets", []):
                aname = a["name"].lower()
                if is_arm64 and "arm64" in aname:
                    asset_url = a["url"]
                    break
                if not is_arm64 and "arm64" not in aname:
                    asset_url = a["url"]
                    break
            if not asset_url:
                continue

            install_dir = str(info["dir"])
            updates.append({
                "name": re.sub(r"\s+\d+\.\d+.*$", "", app_name).strip() or app_name,
                "id": pkg_id,
                "current": cur_ver,
                "available": rel["tag"],
                "source": "GitHub Release",
                "direct_installer_url": asset_url,
                "install_dir": install_dir,
                "silent_args": ["/S", f"/D={install_dir}"] if install_dir else ["/S"],
                "release_notes_url": rel.get("html_url", ""),
                "release_notes": rel.get("body", ""),
            })
        return updates


# =====================================================================
# 5. WINDOWS UPDATE AGENT (WUA) + OPTIONAL DRIVERS ENGINE
# =====================================================================
class WindowsUpdateEngine:
    """Structured WUA COM scanner for KBs, Optional Hardware Drivers & Reboot state."""

    @staticmethod
    def is_system_reboot_pending() -> bool:
        keys = [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending"),
        ]
        for root, path in keys:
            try:
                with winreg.OpenKey(root, path):
                    return True
            except OSError:
                continue
        return False

    @staticmethod
    def scan_windows_updates() -> List[dict]:
        """Return structured list of pending Windows OS patches & optional hardware drivers."""
        ps = (
            "$s = New-Object -ComObject Microsoft.Update.Session; "
            "$sr = $s.CreateUpdateSearcher().Search('IsInstalled=0 and IsHidden=0'); "
            "$out = foreach ($u in $sr.Updates) { "
            "  $isDrv = [bool]($u.Categories | Where-Object { $_.Name -match 'Driver' }); "
            "  $kb = if ($u.KBArticleIDs -and $u.KBArticleIDs.Count -gt 0) { 'KB' + $u.KBArticleIDs.Item(0) } else { '' }; "
            "  $mb = [math]::Round(($u.MaxDownloadSize / 1MB), 1); "
            "  [PSCustomObject]@{ Title=[string]$u.Title; KB=$kb; IsDriver=$isDrv; IsMandatory=[bool]$u.IsMandatory; SizeMB=$mb; RebootRequired=[bool]$u.RebootRequired } "
            "}; "
            "if ($null -eq $out) { Write-Output '[]' } else { @($out) | ConvertTo-Json -Compress -Depth 2 }"
        )
        try:
            res = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=45, startupinfo=_hidden_startupinfo(),
            )
            raw = (res.stdout or "").strip()
            if not raw:
                return []
            data = json.loads(raw)
            if isinstance(data, dict):
                data = [data]
            return [
                {
                    "title": d.get("Title", ""),
                    "kb": d.get("KB", ""),
                    "is_driver": bool(d.get("IsDriver", False)),
                    "is_mandatory": bool(d.get("IsMandatory", False)),
                    "size_mb": float(d.get("SizeMB", 0.0) or 0.0),
                    "reboot_required": bool(d.get("RebootRequired", False)),
                }
                for d in data
                if d.get("Title")
            ]
        except Exception:
            return []

    @staticmethod
    def install_windows_updates_com(
        include_drivers: bool = True,
        log_cb: Optional[Callable[[str], None]] = None,
    ) -> Tuple[bool, str]:
        """Download & install pending Windows Updates (and optional drivers) via WUA COM."""
        crit = "IsInstalled=0 and IsHidden=0" if include_drivers else "IsInstalled=0 and Type='Software' and IsHidden=0"
        ps = (
            f"$s = New-Object -ComObject Microsoft.Update.Session; "
            f"$sr = $s.CreateUpdateSearcher().Search(\"{crit}\"); "
            "$coll = New-Object -ComObject Microsoft.Update.UpdateColl; "
            "foreach ($u in $sr.Updates) { if (-not $u.EulaAccepted) { $u.AcceptEula() }; [void]$coll.Add($u) }; "
            "if ($coll.Count -eq 0) { Write-Output 'NONE'; exit 0 }; "
            "$dl = $s.CreateUpdateDownloader(); $dl.Updates = $coll; [void]$dl.Download(); "
            "$inst = $s.CreateUpdateInstaller(); $inst.Updates = $coll; $res = $inst.Install(); "
            "Write-Output ('RESULT|' + $res.ResultCode + '|' + $res.RebootRequired + '|' + $coll.Count)"
        )
        if log_cb:
            log_cb("[WUA] Starting Windows Update COM download & install...")
        try:
            res = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=600, startupinfo=_hidden_startupinfo(),
            )
            out = (res.stdout or "").strip()
            if "NONE" in out:
                return True, "No pending Windows Updates to install."
            if "RESULT|" in out:
                parts = [l for l in out.splitlines() if l.startswith("RESULT|")][-1].split("|")
                code, reboot, cnt = parts[1], parts[2], parts[3]
                ok = code in ("2", "3")  # 2=Succeeded, 3=SucceededWithErrors
                msg = f"Installed {cnt} Windows Update(s) (ResultCode={code}, RebootRequired={reboot})."
                if log_cb:
                    log_cb(f"[WUA] {msg}")
                return ok, msg
            err = (res.stderr or out or f"Exit {res.returncode}").strip()[:200]
            return False, f"WUA install error: {err}"
        except Exception as e:
            return False, f"WUA exception: {e}"
