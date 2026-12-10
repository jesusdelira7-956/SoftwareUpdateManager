"""
Software Update Manager v3.0 — Phase 3 Local-First AI Advisor
=============================================================
100% Python Standard Library (zero third-party pip packages).
0 MB persistent GPU VRAM overhead (respects RX 6650 XT >= 1200 MB headroom).

Provides:
1. LocalLLMClient  : Auto-detects active local Ollama (127.0.0.1:11434) or LM Studio
                     (127.0.0.1:1234) over HTTP with instant deterministic fallback.
2. ChangelogTriage : Fetches WinGet Release Notes / GitHub Release body on demand
                     and outputs a 1-2 line summary + Risk Tag (Security Fix / Safe Patch / Breaking Change).
3. FailureDiagnoser: Analyzes failed installer exit codes + console tail logs to
                     produce exact root-cause diagnosis and 1-click L2 remediation commands.
"""

import re
import json
import subprocess
import urllib.request
from typing import Dict, List, Optional, Tuple


def _hidden_startupinfo() -> subprocess.STARTUPINFO:
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    return si


class LocalLLMClient:
    """Zero-dependency HTTP client for local Ollama or LM Studio with offline fallback."""

    OLLAMA_BASE = "http://127.0.0.1:11434"
    LMSTUDIO_BASE = "http://127.0.0.1:1234"

    @classmethod
    def detect_backend(cls) -> dict:
        """Probe localhost Ollama and LM Studio endpoints (1.2s timeout, never auto-loads heavy models)."""
        # 1. Check Ollama running/available models
        try:
            req = urllib.request.Request(f"{cls.OLLAMA_BASE}/api/tags")
            with urllib.request.urlopen(req, timeout=1.2) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                models = data.get("models", [])
                if models:
                    # Prefer smaller/faster <= 8B models to preserve RX 6650 XT VRAM headroom
                    models_sorted = sorted(models, key=lambda m: m.get("size", 9_999_999_999))
                    chosen = models_sorted[0].get("name", "")
                    return {"backend": "ollama", "model": chosen, "url": cls.OLLAMA_BASE}
        except Exception:
            pass

        # 2. Check LM Studio OpenAI-compatible server
        try:
            req = urllib.request.Request(f"{cls.LMSTUDIO_BASE}/v1/models")
            with urllib.request.urlopen(req, timeout=1.2) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                models = data.get("data", [])
                if models:
                    chosen = models[0].get("id", "")
                    return {"backend": "lmstudio", "model": chosen, "url": cls.LMSTUDIO_BASE}
        except Exception:
            pass

        return {"backend": "heuristic", "model": "deterministic-rules", "url": ""}

    @classmethod
    def generate(cls, prompt: str, system_prompt: str = "", max_tokens: int = 220, timeout: int = 18) -> Tuple[str, str]:
        """Generate a short response from local LLM, returning (text, backend_label)."""
        info = cls.detect_backend()
        backend = info["backend"]
        model = info["model"]

        if backend == "ollama" and model:
            payload = json.dumps({
                "model": model,
                "prompt": f"{system_prompt}\n\n{prompt}".strip(),
                "stream": False,
                "keep_alive": "60s",
                "options": {"num_predict": max_tokens, "temperature": 0.2},
            }).encode("utf-8")
            try:
                req = urllib.request.Request(
                    f"{cls.OLLAMA_BASE}/api/generate",
                    data=payload,
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    txt = (data.get("response") or "").strip()
                    if txt:
                        return txt, f"Ollama ({model})"
            except Exception:
                pass

        if backend == "lmstudio" and model:
            payload = json.dumps({
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt or "You are a concise Windows software security analyst."},
                    {"role": "user", "content": prompt},
                ],
                "max_tokens": max_tokens,
                "temperature": 0.2,
            }).encode("utf-8")
            try:
                req = urllib.request.Request(
                    f"{cls.LMSTUDIO_BASE}/v1/chat/completions",
                    data=payload,
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    choices = data.get("choices", [])
                    if choices:
                        txt = (choices[0].get("message", {}).get("content") or "").strip()
                        if txt:
                            return txt, f"LM Studio ({model})"
            except Exception:
                pass

        return "", "Heuristic (Offline)"


class ChangelogTriage:
    """Fetches WinGet/GitHub release notes and returns a 1-2 line summary + Risk Tag."""

    @staticmethod
    def fetch_release_notes(pkg_id: str, existing_notes: str = "", existing_url: str = "") -> Tuple[str, str]:
        if existing_notes:
            return existing_notes[:2000], existing_url
        if not pkg_id or ":" in pkg_id:
            return "", existing_url

        try:
            res = subprocess.run(
                ["winget", "show", "--id", pkg_id, "--exact", "--accept-source-agreements"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=15, startupinfo=_hidden_startupinfo(),
            )
            out = res.stdout or ""
            url_m = re.search(r"Release Notes Url:\s*(https?://\S+)", out, re.IGNORECASE)
            notes_url = url_m.group(1).strip() if url_m else existing_url
            notes_m = re.search(r"Release Notes:\s*(.+?)(?:\n[A-Z][a-zA-Z ]+:|\Z)", out, re.DOTALL)
            notes = notes_m.group(1).strip() if notes_m else ""
            return notes[:2000], notes_url
        except Exception:
            return "", existing_url

    @staticmethod
    def _heuristic_risk_and_summary(notes: str, current_ver: str, avail_ver: str) -> Tuple[str, str]:
        low = (notes or "").lower()
        if any(k in low for k in ("cve-", "security fix", "vulnerability", "rce", "privilege escalation", "zero-day", "patch security")):
            risk = "🛡️ Security Fix"
        elif any(k in low for k in ("breaking change", "breaking:", "removed support", "deprecated", "migration required")):
            risk = "⚠️ Breaking Change"
        else:
            c_maj = re.findall(r"\d+", str(current_ver or ""))[:1]
            a_maj = re.findall(r"\d+", str(avail_ver or ""))[:1]
            if c_maj and a_maj and int(a_maj[0]) > int(c_maj[0]):
                risk = "⚠️ Breaking Change"
            else:
                risk = "🟢 Safe Patch"

        if notes:
            cleaned = [l.strip(" -*•\t") for l in notes.splitlines() if len(l.strip()) > 10]
            summary = " | ".join(cleaned[:2])[:220] if cleaned else f"Routine update from {current_ver} to {avail_ver}."
        else:
            summary = f"Update from {current_ver} to {avail_ver}. No inline release notes in manifest."
        return risk, summary

    @classmethod
    def summarize_update(
        cls,
        pkg_id: str,
        app_name: str,
        current_ver: str,
        avail_ver: str,
        existing_notes: str = "",
        existing_url: str = "",
    ) -> dict:
        notes, notes_url = cls.fetch_release_notes(pkg_id, existing_notes, existing_url)
        h_risk, h_summary = cls._heuristic_risk_and_summary(notes, current_ver, avail_ver)

        if notes:
            prompt = (
                f"Package: {app_name} ({pkg_id}) updating {current_ver} -> {avail_ver}.\n"
                f"Release notes excerpt:\n{notes[:1200]}\n\n"
                "Respond in 2 short lines:\n"
                "RISK: [Security Fix | Safe Patch | Breaking Change]\n"
                "SUMMARY: <1-2 concise sentences explaining user impact>"
            )
            llm_text, backend = LocalLLMClient.generate(prompt, max_tokens=160)
            if llm_text:
                risk = h_risk
                if "security fix" in llm_text.lower():
                    risk = "🛡️ Security Fix"
                elif "breaking change" in llm_text.lower():
                    risk = "⚠️ Breaking Change"
                elif "safe patch" in llm_text.lower():
                    risk = "🟢 Safe Patch"
                m_sum = re.search(r"SUMMARY:\s*(.+)", llm_text, re.IGNORECASE | re.DOTALL)
                summary = (m_sum.group(1).strip() if m_sum else llm_text)[:320]
                return {
                    "risk_tag": risk,
                    "summary": summary,
                    "backend": backend,
                    "notes_url": notes_url,
                }

        return {
            "risk_tag": h_risk,
            "summary": h_summary,
            "backend": "Heuristic (Offline)",
            "notes_url": notes_url,
        }


class FailureDiagnoser:
    """Diagnoses failed update logs and generates actionable Level 2 remediation commands."""

    @classmethod
    def diagnose(cls, app_name: str, pkg_id: str, exit_code: int, log_tail: str) -> dict:
        u_code = exit_code & 0xFFFFFFFF
        low = (log_tail or "").lower()

        # Deterministic rule diagnosis & safe remediation command
        root_cause = f"Installer exited with code {exit_code} (0x{u_code:08X})."
        fix_label = "Retry Interactive Upgrade"
        fix_cmd = ["winget", "upgrade", "--id", pkg_id, "--exact", "--accept-source-agreements", "--accept-package-agreements"]

        if exit_code == 1618 or u_code == 0x8A150102 or "another installation is already in progress" in low:
            root_cause = "Windows Installer (MSI) mutex was busy with another concurrent setup process (Code 1618)."
            fix_label = "Wait & Retry Silent Upgrade"
            fix_cmd = ["winget", "upgrade", "--id", pkg_id, "--exact", "--silent", "--accept-source-agreements", "--accept-package-agreements"]
        elif u_code == 0x8A150011 or "hash does not match" in low:
            root_cause = "Downloaded installer SHA-256 did not match the cached WinGet manifest (upstream vendor updated installer)."
            fix_label = "Refresh WinGet Sources & Retry"
            fix_cmd = ["winget", "source", "update", "--accept-source-agreements"]
        elif u_code in (0x8A150101, 0x8A150103) or "in use" in low or "locked" in low:
            root_cause = f"{app_name} has locked files open in memory. Close the running application before upgrading."
            fix_label = "Retry Upgrade After Closing App"
        elif u_code == 0x8A150006 or "access is denied" in low or "scope" in low:
            root_cause = "Installer scope or permission mismatch between User and Machine installations."
            fix_label = "Retry with --scope user"
            fix_cmd = ["winget", "upgrade", "--id", pkg_id, "--exact", "--scope", "user", "--silent", "--accept-source-agreements", "--accept-package-agreements"]
        elif u_code == 0x8A15002B or "no applicable upgrade" in low:
            root_cause = "WinGet metadata does not match the locally installed architecture or installer type."
            fix_label = "Force Reinstall Latest via WinGet"
            fix_cmd = ["winget", "install", "--id", pkg_id, "--exact", "--force", "--silent", "--accept-source-agreements", "--accept-package-agreements"]

        # Enrich with local LLM if available
        prompt = (
            f"Windows software update failed for {app_name} ({pkg_id}), exit code {exit_code} (0x{u_code:08X}).\n"
            f"Installer log tail:\n{(log_tail or '')[-1200:]}\n\n"
            "Give a 2-sentence root cause explanation and the single safest fix step."
        )
        llm_txt, backend = LocalLLMClient.generate(prompt, max_tokens=160)
        if llm_txt:
            root_cause = llm_txt[:420]

        return {
            "app_name": app_name,
            "pkg_id": pkg_id,
            "exit_code": exit_code,
            "root_cause": root_cause,
            "fix_label": fix_label,
            "fix_command": fix_cmd,
            "backend": backend,
        }
