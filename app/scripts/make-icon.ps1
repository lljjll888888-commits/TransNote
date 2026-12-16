# Generate src-tauri/icons/icon.ico
#
# Builds a 32x32 BMP-format ICO from raw bytes (no System.Drawing dependency).
# Replace src-tauri/icons/icon.ico with your own artwork when ready.
#
# ASCII-only on purpose: Windows PowerShell reads BOM-less .ps1 as ANSI.

$ErrorActionPreference = 'Stop'

$SIZE = 32
$r = 79; $g = 140; $b = 255   # brand blue

# ---- pixel data: BMP is bottom-up, BGR, rows padded to 4 bytes ----
$rowStride = [int]($SIZE * 4)
$pixelBytes = New-Object byte[] ($rowStride * $SIZE)

$radius = 7.0
$cx = ($SIZE - 1) / 2.0
$cy = ($SIZE - 1) / 2.0

for ($y = 0; $y -lt $SIZE; $y++) {
    for ($x = 0; $x -lt $SIZE; $x++) {
        # rounded-corner mask
        $dx = [Math]::Max([Math]::Abs($x - $cx) - ($cx - $radius), 0)
        $dy = [Math]::Max([Math]::Abs($y - $cy) - ($cy - $radius), 0)
        $dist = [Math]::Sqrt($dx * $dx + $dy * $dy)

        $alpha = 255
        if ($dist -gt $radius) { $alpha = 0 }
        elseif ($dist -gt ($radius - 1.0)) { $alpha = [int](255 * ($radius - $dist)) }

        $fileRow = $SIZE - 1 - $y
        $offset = $fileRow * $rowStride + $x * 4

        # ring with a gap on the right -> looks like a "C"
        $ox = $x - $cx
        $oy = $y - $cy
        $orad = [Math]::Sqrt($ox * $ox + $oy * $oy)
        $isRing = ($orad -gt 6.5 -and $orad -lt 10.5)
        $angle = [Math]::Atan2($oy, $ox)
        $isGap = ($angle -gt -0.9 -and $angle -lt 0.9)

        if ($isRing -and -not $isGap) {
            $pixelBytes[$offset + 0] = 255
            $pixelBytes[$offset + 1] = 255
            $pixelBytes[$offset + 2] = 255
        } else {
            $pixelBytes[$offset + 0] = [byte]$b
            $pixelBytes[$offset + 1] = [byte]$g
            $pixelBytes[$offset + 2] = [byte]$r
        }
        $pixelBytes[$offset + 3] = [byte]$alpha
    }
}

# ---- AND mask (unused at 32bpp but must be present) ----
$maskStride = [int]([Math]::Ceiling($SIZE / 32.0) * 4)
$maskBytes = New-Object byte[] ($maskStride * $SIZE)

# ---- BITMAPINFOHEADER (height doubled: XOR + AND) ----
$ms = [System.IO.MemoryStream]::new()
$bw = [System.IO.BinaryWriter]::new($ms)
$bw.Write([UInt32]40)
$bw.Write([Int32]$SIZE)
$bw.Write([Int32]($SIZE * 2))
$bw.Write([UInt16]1)
$bw.Write([UInt16]32)
$bw.Write([UInt32]0)
$bw.Write([UInt32]($pixelBytes.Length + $maskBytes.Length))
$bw.Write([Int32]0)
$bw.Write([Int32]0)
$bw.Write([UInt32]0)
$bw.Write([UInt32]0)
$bw.Flush()
$header = $ms.ToArray()
$bw.Dispose()

$imageData = New-Object byte[] ($header.Length + $pixelBytes.Length + $maskBytes.Length)
[Array]::Copy($header, 0, $imageData, 0, $header.Length)
[Array]::Copy($pixelBytes, 0, $imageData, $header.Length, $pixelBytes.Length)
[Array]::Copy($maskBytes, 0, $imageData, $header.Length + $pixelBytes.Length, $maskBytes.Length)

# ---- ICONDIR + ICONDIRENTRY ----
$outDir = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\src-tauri\icons'))
New-Item -ItemType Directory -Force -Path $outDir | Out-Null
$outPath = Join-Path $outDir 'icon.ico'

$out = [System.IO.BinaryWriter]::new([System.IO.File]::Create($outPath))
$out.Write([UInt16]0)
$out.Write([UInt16]1)
$out.Write([UInt16]1)
$out.Write([Byte]$SIZE)
$out.Write([Byte]$SIZE)
$out.Write([Byte]0)
$out.Write([Byte]0)
$out.Write([UInt16]1)
$out.Write([UInt16]32)
$out.Write([UInt32]$imageData.Length)
$out.Write([UInt32]22)
$out.Write($imageData)
$out.Flush()
$out.Dispose()

Write-Host ('Icon written: {0} ({1} bytes)' -f $outPath, $imageData.Length)
