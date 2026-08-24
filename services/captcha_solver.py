"""100% free automatic CAPTCHA handling — browser automation only (no API keys)."""

from __future__ import annotations

import random
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin

from config import Config
from services.logging_service import get_logger
from services.stealth import human_mouse_nudge, human_pause

logger = get_logger("browser")

IsBlockedFn = Callable[[], bool]


class FreeCaptchaSolver:
    """
    Attempt to clear Google CAPTCHA / consent pages using Playwright only.

    Strategy order:
    1. Dismiss cookie/consent interstitials
    2. Click the reCAPTCHA checkbox (often auto-passes on real Chrome)
    3. Submit the form when a token appears
    4. Try the free audio challenge + speech recognition (if installed)
    5. Poll until the block clears (up to CAPTCHA_SOLVE_TIMEOUT_SECONDS)
    """

    def __init__(self, *, worker_id: int = 0) -> None:
        self._worker_id = worker_id

    @property
    def enabled(self) -> bool:
        return bool(Config.CAPTCHA_AUTO_SOLVE)

    def solve(self, page: Any, *, is_blocked: IsBlockedFn) -> bool:
        if not self.enabled:
            return False

        logger.info(
            "Worker %s: free auto CAPTCHA solve started (timeout=%ss).",
            self._worker_id,
            Config.CAPTCHA_SOLVE_TIMEOUT_SECONDS,
        )
        deadline = time.monotonic() + max(10.0, float(Config.CAPTCHA_SOLVE_TIMEOUT_SECONDS))

        steps = (
            self._dismiss_consent,
            self._click_recaptcha_checkbox,
            self._submit_if_token_ready,
            self._try_audio_challenge,
            self._click_recaptcha_checkbox,
            self._submit_if_token_ready,
        )
        for step in steps:
            if not is_blocked():
                return True
            if time.monotonic() >= deadline:
                break
            try:
                step(page)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Worker %s: CAPTCHA step %s failed: %s", self._worker_id, step.__name__, exc)
            human_pause(0.8, 1.6)
            if self._wait_until_clear(page, is_blocked=is_blocked, deadline=deadline):
                return True

        return self._wait_until_clear(page, is_blocked=is_blocked, deadline=deadline)

    def _wait_until_clear(
        self,
        page: Any,
        *,
        is_blocked: IsBlockedFn,
        deadline: float,
    ) -> bool:
        poll_ms = max(1000, int(Config.CAPTCHA_SOLVE_POLL_SECONDS * 1000))
        while time.monotonic() < deadline:
            if not is_blocked():
                logger.info("Worker %s: CAPTCHA cleared.", self._worker_id)
                return True
            if self._has_recaptcha_token(page):
                self._submit_captcha_form(page)
                human_pause(1.0, 2.0)
                if not is_blocked():
                    return True
            try:
                page.wait_for_timeout(poll_ms)
            except Exception:  # noqa: BLE001
                time.sleep(poll_ms / 1000.0)
        return not is_blocked()

    def _dismiss_consent(self, page: Any) -> None:
        selectors = (
            "button#L2AGLb",
            "button[aria-label*='Accept']",
            "button:has-text('Accept all')",
            "button:has-text('I agree')",
            "button:has-text('Reject all')",
            "form[action*='consent'] button",
            "div[role='dialog'] button",
        )
        for selector in selectors:
            try:
                locator = page.locator(selector).first
                locator.wait_for(state="visible", timeout=800)
                human_mouse_nudge(page)
                locator.click(timeout=3000)
                logger.info("Worker %s: dismissed consent via %s", self._worker_id, selector)
                page.wait_for_timeout(1200)
                return
            except Exception:  # noqa: BLE001
                continue

    def _click_recaptcha_checkbox(self, page: Any) -> None:
        human_mouse_nudge(page)
        human_pause(0.4, 0.9)

        anchor = self._find_anchor_frame(page)
        if anchor is not None:
            checkbox = anchor.locator("#recaptcha-anchor")
            try:
                checkbox.wait_for(state="visible", timeout=5000)
                checkbox.click(timeout=8000)
                logger.info("Worker %s: clicked reCAPTCHA checkbox.", self._worker_id)
                page.wait_for_timeout(random.randint(1500, 2800))
                return
            except Exception as exc:  # noqa: BLE001
                logger.debug("Worker %s: anchor checkbox click failed: %s", self._worker_id, exc)

        # Frame locator fallback
        try:
            frame = page.frame_locator('iframe[src*="recaptcha"][src*="anchor"]').first
            frame.locator("#recaptcha-anchor").click(timeout=8000)
            logger.info("Worker %s: clicked reCAPTCHA checkbox (frame locator).", self._worker_id)
            page.wait_for_timeout(random.randint(1500, 2800))
        except Exception as exc:  # noqa: BLE001
            logger.debug("Worker %s: frame locator checkbox failed: %s", self._worker_id, exc)

    def _submit_if_token_ready(self, page: Any) -> None:
        if not self._has_recaptcha_token(page):
            return
        self._submit_captcha_form(page)

    def _submit_captcha_form(self, page: Any) -> None:
        submitted = page.evaluate(
            """() => {
              const token = document.querySelector('#g-recaptcha-response, [name="g-recaptcha-response"]');
              if (token && token.value) {
                const widget = document.querySelector('.g-recaptcha[data-callback]');
                if (widget) {
                  const cb = widget.getAttribute('data-callback');
                  if (cb && typeof window[cb] === 'function') {
                    window[cb](token.value);
                    return 'callback';
                  }
                }
                if (typeof window.submitCallback === 'function') {
                  window.submitCallback(token.value);
                  return 'submitCallback';
                }
              }
              const form = document.querySelector('#captcha-form')
                || document.querySelector('form[action*="sorry"]')
                || document.querySelector('form');
              if (form) {
                form.submit();
                return 'form';
              }
              const btn = document.querySelector('#captcha-form button, form button[type="submit"], input[type="submit"]');
              if (btn) { btn.click(); return 'button'; }
              return '';
            }"""
        )
        if submitted:
            logger.info("Worker %s: submitted CAPTCHA form (%s).", self._worker_id, submitted)
        try:
            page.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception:  # noqa: BLE001
            pass
        page.wait_for_timeout(1200)

    def _try_audio_challenge(self, page: Any) -> None:
        """Best-effort audio CAPTCHA using free speech_recognition (optional dependency)."""
        try:
            import speech_recognition as sr  # type: ignore[import-untyped]
        except ImportError:
            logger.debug(
                "Worker %s: speech_recognition not installed — skipping audio CAPTCHA.",
                self._worker_id,
            )
            return

        bframe = self._find_challenge_frame(page)
        if bframe is None:
            return

        try:
            audio_btn = bframe.locator("#recaptcha-audio-button, .rc-button-audio")
            if not audio_btn.count():
                return
            audio_btn.first.click(timeout=5000)
            bframe.locator("#audio-source, .rc-audiochallenge-tdownload-link a").first.wait_for(
                state="visible", timeout=8000
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Worker %s: audio button unavailable: %s", self._worker_id, exc)
            return

        audio_url = self._extract_audio_url(bframe)
        if not audio_url:
            return

        audio_path = self._download_audio(page, audio_url)
        if audio_path is None:
            return

        try:
            text = self._transcribe_audio(audio_path, sr)
        finally:
            try:
                audio_path.unlink(missing_ok=True)
            except OSError:
                pass

        if not text:
            return

        answer = re.sub(r"[^a-z0-9 ]", "", text.lower()).strip()
        if not answer:
            return

        try:
            bframe.locator("#audio-response").fill(answer)
            bframe.locator("#recaptcha-verify-button, #recaptcha-audio-button").first.click(
                timeout=5000
            )
            logger.info("Worker %s: submitted audio CAPTCHA answer.", self._worker_id)
            page.wait_for_timeout(2500)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Worker %s: audio answer submit failed: %s", self._worker_id, exc)

    def _extract_audio_url(self, frame: Any) -> str:
        for selector in ("#audio-source", ".rc-audiochallenge-tdownload-link a"):
            try:
                locator = frame.locator(selector).first
                href = locator.get_attribute("href") or locator.get_attribute("src")
                if href:
                    return href
            except Exception:  # noqa: BLE001
                continue
        return ""

    def _download_audio(self, page: Any, audio_url: str) -> Path | None:
        try:
            absolute = urljoin(page.url or "", audio_url)
            response = page.request.get(absolute, timeout=20000)
            if not response.ok:
                return None
            suffix = ".mp3" if ".mp3" in absolute.lower() else ".wav"
            path = Path(tempfile.gettempdir()) / f"glpa_captcha_{self._worker_id}_{int(time.time())}{suffix}"
            path.write_bytes(response.body())
            return path
        except Exception as exc:  # noqa: BLE001
            logger.debug("Worker %s: audio download failed: %s", self._worker_id, exc)
            return None

    def _transcribe_audio(self, path: Path, sr_module: Any) -> str:
        recognizer = sr_module.Recognizer()
        wav_path = path
        if path.suffix.lower() == ".mp3":
            wav_path = self._mp3_to_wav(path)
            if wav_path is None:
                return ""
        try:
            with sr_module.AudioFile(str(wav_path)) as source:
                audio = recognizer.record(source)
            return recognizer.recognize_google(audio)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Worker %s: speech recognition failed: %s", self._worker_id, exc)
            return ""
        finally:
            if wav_path != path:
                try:
                    wav_path.unlink(missing_ok=True)
                except OSError:
                    pass

    @staticmethod
    def _mp3_to_wav(mp3_path: Path) -> Path | None:
        try:
            from pydub import AudioSegment  # type: ignore[import-untyped]

            wav_path = mp3_path.with_suffix(".wav")
            AudioSegment.from_mp3(str(mp3_path)).export(str(wav_path), format="wav")
            return wav_path
        except Exception:
            return None

    @staticmethod
    def _has_recaptcha_token(page: Any) -> bool:
        try:
            return bool(
                page.evaluate(
                    """() => {
                      const ta = document.querySelector('#g-recaptcha-response, [name="g-recaptcha-response"]');
                      return !!(ta && ta.value && ta.value.length > 20);
                    }"""
                )
            )
        except Exception:  # noqa: BLE001
            return False

    @staticmethod
    def _find_anchor_frame(page: Any) -> Any | None:
        for frame in page.frames:
            url = (frame.url or "").lower()
            if "recaptcha" in url and "anchor" in url:
                return frame
        return None

    @staticmethod
    def _find_challenge_frame(page: Any) -> Any | None:
        for frame in page.frames:
            url = (frame.url or "").lower()
            if "recaptcha" in url and "bframe" in url:
                return frame
        return None


# Backwards-compatible alias used by PlaywrightService.
CaptchaSolver = FreeCaptchaSolver
