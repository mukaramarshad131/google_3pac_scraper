"""Anti-detection helpers for a more human-like Google Search session."""

from __future__ import annotations

import random
import time
from typing import Any

# Comprehensive stealth init script applied to every new document.
STEALTH_INIT_SCRIPT = r"""
(() => {
  try {
    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
  } catch (e) {}

  try {
    window.chrome = window.chrome || { runtime: {}, loadTimes: function(){}, csi: function(){}, app: {} };
  } catch (e) {}

  try {
    Object.defineProperty(navigator, 'languages', { get: () => ['en-AU', 'en-GB', 'en'] });
  } catch (e) {}

  try {
    Object.defineProperty(navigator, 'platform', { get: () => 'Win32' });
  } catch (e) {}

  try {
    Object.defineProperty(navigator, 'hardwareConcurrency', { get: () => 8 });
  } catch (e) {}

  try {
    Object.defineProperty(navigator, 'deviceMemory', { get: () => 8 });
  } catch (e) {}

  try {
    Object.defineProperty(navigator, 'maxTouchPoints', { get: () => 0 });
  } catch (e) {}

  try {
    const originalQuery = window.navigator.permissions.query;
    window.navigator.permissions.query = (parameters) => (
      parameters && parameters.name === 'notifications'
        ? Promise.resolve({ state: Notification.permission })
        : originalQuery(parameters)
    );
  } catch (e) {}

  try {
    Object.defineProperty(navigator, 'plugins', {
      get: () => [
        { name: 'Chrome PDF Plugin', filename: 'internal-pdf-viewer', description: 'Portable Document Format' },
        { name: 'Chrome PDF Viewer', filename: 'mhjfbmdgcfjbbpaeojofohoefgiehjai', description: '' },
        { name: 'Native Client', filename: 'internal-nacl-plugin', description: '' },
      ],
    });
  } catch (e) {}

  try {
    // Pass basic iframe chrome checks
    const getParameter = WebGLRenderingContext.prototype.getParameter;
    WebGLRenderingContext.prototype.getParameter = function(parameter) {
      if (parameter === 37445) return 'Intel Inc.';
      if (parameter === 37446) return 'Intel(R) UHD Graphics 620';
      return getParameter.call(this, parameter);
    };
  } catch (e) {}

  try {
    const elementDescriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetHeight');
    if (elementDescriptor && elementDescriptor.get) {
      // leave default — avoid breaking layout measurements
    }
  } catch (e) {}
})();
"""


def human_pause(min_s: float, max_s: float) -> None:
    """Sleep a random duration in [min_s, max_s]."""
    low = max(0.05, float(min_s))
    high = max(low, float(max_s))
    time.sleep(random.uniform(low, high))


def delay_with_jitter(base_seconds: float, jitter_ratio: float = 0.35) -> None:
    """
    Sleep around base_seconds with ±jitter_ratio randomness.

    Allows short bases (down to 0.1s) for high-throughput sessions.
    """
    base = max(0.1, float(base_seconds))
    ratio = max(0.0, min(0.9, float(jitter_ratio)))
    delta = base * ratio
    human_pause(max(0.05, base - delta), base + delta)


def human_type(page: Any, selector: str, text: str) -> None:
    """Click a field and type text with per-character delays."""
    locator = page.locator(selector).first
    locator.click(timeout=5000)
    human_pause(0.15, 0.4)
    # Clear existing value
    try:
        page.keyboard.press("Control+A")
        human_pause(0.05, 0.12)
        page.keyboard.press("Backspace")
        human_pause(0.08, 0.2)
    except Exception:  # noqa: BLE001
        pass
    locator.type(text, delay=random.randint(45, 120))


def human_scroll(page: Any) -> None:
    """Light scroll to mimic reading the SERP before extraction."""
    try:
        page.mouse.wheel(0, random.randint(180, 420))
        human_pause(0.25, 0.7)
        page.mouse.wheel(0, random.randint(-120, -40))
        human_pause(0.15, 0.45)
    except Exception:  # noqa: BLE001
        pass


def human_mouse_nudge(page: Any) -> None:
    """Small random mouse movements."""
    try:
        x = random.randint(120, 900)
        y = random.randint(120, 600)
        page.mouse.move(x, y, steps=random.randint(8, 18))
        human_pause(0.1, 0.35)
    except Exception:  # noqa: BLE001
        pass


def random_viewport() -> dict[str, int]:
    """Pick a realistic desktop viewport."""
    choices = (
        {"width": 1366, "height": 768},
        {"width": 1440, "height": 900},
        {"width": 1536, "height": 864},
        {"width": 1920, "height": 1080},
    )
    return dict(random.choice(choices))
