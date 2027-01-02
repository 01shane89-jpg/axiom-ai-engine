"""The words in pictures (diagrams, screenshots, scanned pages), so the file brain can search them.

Windows' own text recognition (Windows.Media.Ocr) does the reading, on this computer, with nothing to
install and nothing sent anywhere. There is no reader on other systems yet: pictures are then left out.

Pictures are untrusted: they are decoded in a separate low-priority process with a time limit, and the
words that come back are data. Machine reading makes mistakes, so what it finds is always marked as such.
"""

from __future__ import annotations

import base64
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

PICTURE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp"}
MAX_PICTURE_BYTES = 30 * 1024 * 1024
MAX_PIXELS = 100_000_000
BATCH = 20
START_SECONDS = 30  # starting PowerShell and the reader
PICTURE_SECONDS = 10
MIN_WORDS = 8  # fewer is a photo with a stray sign in it, or noise

# Bytes go in through a stream, not a path: the Windows file API used here refuses long paths.
_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$paths = @([Console]::In.ReadToEnd() | ConvertFrom-Json | ForEach-Object { $_ })
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics, ContentType = WindowsRuntime]
$asTask = @([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Wait-For($operation, $type) {
  $task = $asTask.MakeGenericMethod($type).Invoke($null, @($operation))
  $task.Wait()
  $task.Result
}
$reader = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (-not $reader) {
  $language = @([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages)[0]
  if ($language) { $reader = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($language) }
}
if (-not $reader) { [Console]::Out.WriteLine('none'); exit 0 }
[Console]::Out.WriteLine("reader`t$($reader.RecognizerLanguage.LanguageTag)`t$([Environment]::OSVersion.Version)")
$largest = [Windows.Media.Ocr.OcrEngine]::MaxImageDimension
for ($i = 0; $i -lt $paths.Count; $i++) {
  $words = ''; $state = 'failed'
  try {
    $memory = New-Object IO.MemoryStream (, [IO.File]::ReadAllBytes($paths[$i]))
    $stream = [IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($memory)
    $decoder = Wait-For ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    if ([double]$decoder.PixelWidth * $decoder.PixelHeight -le MAX_PIXELS) {
      $side = [Math]::Max($decoder.PixelWidth, $decoder.PixelHeight)
      $scale = [Math]::Min($(if ($side -lt 2000) { 2.0 } else { 1.0 }), $largest / $side)  # small print reads better enlarged
      $change = New-Object Windows.Graphics.Imaging.BitmapTransform
      $change.ScaledWidth = [uint32][Math]::Max(1, [Math]::Floor($decoder.PixelWidth * $scale))
      $change.ScaledHeight = [uint32][Math]::Max(1, [Math]::Floor($decoder.PixelHeight * $scale))
      $change.InterpolationMode = [Windows.Graphics.Imaging.BitmapInterpolationMode]::Fant
      $bitmap = Wait-For ($decoder.GetSoftwareBitmapAsync([Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8,
        [Windows.Graphics.Imaging.BitmapAlphaMode]::Premultiplied, $change,
        [Windows.Graphics.Imaging.ExifOrientationMode]::RespectExifOrientation,
        [Windows.Graphics.Imaging.ColorManagementMode]::DoNotColorManage)) ([Windows.Graphics.Imaging.SoftwareBitmap])
      $found = Wait-For ($reader.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
      $words = @($found.Lines | ForEach-Object { $_.Text }) -join "`n"
      $state = 'ok'
      $bitmap.Dispose()
    }
    $stream.Dispose()
  } catch { $words = ''; $state = 'failed' }
  [Console]::Out.WriteLine("$i`t$state`t$([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($words)))")
  [Console]::Out.Flush()
}
""".replace("MAX_PIXELS", str(MAX_PIXELS))


@dataclass
class Reading:
    """What one run of the reader got through. text[i] is "" for a picture with no words worth keeping and
    None for one that couldn't be read; pictures missing from text were not reached."""

    tool: str  # "" when this computer has no reader
    version: str
    text: dict[int, str | None]


def worth_keeping(text: str) -> bool:
    """False for photos and for noise: too few words, or mostly loose marks."""
    pieces = text.split()
    words = [piece for piece in pieces if re.search(r"[^\W\d_]{3,}", piece)]
    return len(words) >= MIN_WORDS and len(words) >= len(pieces) * 0.4


def read(paths: list[Path]) -> Reading:
    """Read up to BATCH pictures, oldest position first."""
    if sys.platform != "win32" or not paths:
        return Reading("", "", {})
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
    try:
        done = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _SCRIPT],
            input=json.dumps([str(path) for path in paths]).encode("ascii"),
            capture_output=True, timeout=START_SECONDS + PICTURE_SECONDS * len(paths), check=False, creationflags=flags,
        )
        output = done.stdout
    except subprocess.TimeoutExpired as late:
        output = late.stdout or b""  # keep what it finished; the picture it hung on is the first one missing
    except OSError:
        return Reading("", "", {})
    return parse(output, len(paths))


def parse(output: bytes, asked: int) -> Reading:
    lines = output.decode("ascii", "replace").splitlines()
    head = lines[0].split("\t") if lines else []
    if len(head) != 3 or head[0] != "reader":
        return Reading("", "", {})
    texts: dict[int, str | None] = {}
    for line in lines[1:]:
        parts = line.split("\t")
        if len(parts) != 3 or not parts[0].isdigit() or int(parts[0]) >= asked:
            continue
        try:
            text = base64.b64decode(parts[2], validate=True).decode("utf-8", "replace")
        except ValueError:
            continue
        texts[int(parts[0])] = None if parts[1] != "ok" else text if worth_keeping(text) else ""
    if len(texts) < asked:  # it hung or crashed: never let one picture stop the ones after it
        texts[next(number for number in range(asked) if number not in texts)] = None
    return Reading(f"Windows text recognition ({head[1]})", head[2], texts)
