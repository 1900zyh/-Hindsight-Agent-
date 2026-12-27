# Rebuild the Windows application icon using only System.Drawing.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing

function New-RoundedShape([single]$x, [single]$y, [single]$w, [single]$h, [single]$r) {
    $p = [System.Drawing.Drawing2D.GraphicsPath]::new()
    $d = $r * 2
    $p.AddArc($x, $y, $d, $d, 180, 90)
    $p.AddArc(($x+$w-$d), $y, $d, $d, 270, 90)
    $p.AddArc(($x+$w-$d), ($y+$h-$d), $d, $d, 0, 90)
    $p.AddArc($x, ($y+$h-$d), $d, $d, 90, 90)
    $p.CloseFigure()
    return $p
}

function New-HindsightBitmap([int]$size) {
    # Render in a 16-unit design grid, aligning the strokes on small icons.
    $scale = if ($size -le 64) { 8 } else { 4 }
    $large = [System.Drawing.Bitmap]::new(($size*$scale), ($size*$scale))
    $g = [System.Drawing.Graphics]::FromImage($large)
    $result = [System.Drawing.Bitmap]::new($size, $size)
    $dest = [System.Drawing.Graphics]::FromImage($result)
    $bounds = [System.Drawing.RectangleF]::new(0, 0, 16, 16)
    $bg = [System.Drawing.Drawing2D.LinearGradientBrush]::new($bounds,
        [System.Drawing.Color]::FromArgb(92, 84, 219), [System.Drawing.Color]::FromArgb(28, 28, 98), 54.0)
    $mint = [System.Drawing.SolidBrush]::new([System.Drawing.Color]::FromArgb(73, 245, 212))
    $inset = if ($size -le 24) { 0.05 } else { 0.32 }
    $tile = New-RoundedShape $inset $inset (16-2*$inset) (16-2*$inset) 3.8
    $unit = 16.0/$size
    $left = [Math]::Round(3.78/$unit)*$unit
    $inner = [Math]::Round(6.14/$unit)*$unit
    $top = [Math]::Round(3.34/$unit)*$unit
    $bar = [Math]::Round(7.04/$unit)*$unit
    $bottom = [Math]::Round(9.1/$unit)*$unit
    $cap = [Math]::Min(0.52, ($inner-$left)*0.21)
    $stem = New-RoundedShape $left $top ($inner-$left) (16-2*$top) $cap
    $right = New-RoundedShape (16-$inner) 6.49 ($inner-$left) (16-$top-6.49) $cap
    try {
        $g.SmoothingMode = 'AntiAlias'
        $g.PixelOffsetMode = 'Half'
        $g.ScaleTransform(($size*$scale/16.0), ($size*$scale/16.0))
        $g.FillPath($bg, $tile)
        $g.FillPath([System.Drawing.Brushes]::White, $stem)
        $g.FillPath([System.Drawing.Brushes]::White, $right)
        $g.FillRectangle([System.Drawing.Brushes]::White, [single]($inner-0.5), [single]$bar,
            [single](17-2*$inner), [single]($bottom-$bar))
        $g.FillEllipse($mint, [single](16-($left+$inner)/2-1.49), [single]2.75, [single]2.98, [single]2.98)
        $dest.InterpolationMode = 'HighQualityBicubic'
        $dest.PixelOffsetMode = 'Half'
        $dest.DrawImage($large, 0, 0, $size, $size)
        return $result
    } finally {
        foreach ($item in @($tile, $stem, $right, $mint, $bg, $g, $large, $dest)) { $item.Dispose() }
    }
}

function Write-HindsightFrame([System.IO.BinaryWriter]$writer, [System.Drawing.Bitmap]$bmp) {
    $size = $bmp.Width
    if ($size -ge 64) {
        $bmp.Save($writer.BaseStream, [System.Drawing.Imaging.ImageFormat]::Png)
        return
    }
    # Small frames use BGRA and a bottom-up, DWORD-aligned transparency mask.
    $stride = [int]([Math]::Ceiling($size/32.0)*4)
    $mask = [byte[]]::new($stride*$size)
    $writer.Write([int]40)
    $writer.Write([int]$size)
    $writer.Write([int](2*$size))
    $writer.Write([uint16]1)
    $writer.Write([uint16]32)
    $writer.Write([byte[]]::new(24))
    for ($row=0; $row -lt $size; $row++) {
        for ($col=0; $col -lt $size; $col++) {
            $color = $bmp.GetPixel($col, ($size-1-$row))
            $writer.Write($color.ToArgb())
            if ($color.A -eq 0) {
                $index = $row*$stride + ($col -shr 3)
                $mask[$index] = $mask[$index] -bor (128 -shr ($col % 8))
            }
        }
    }
    $writer.Write($mask)
}

$sizes = @(16,20,24,32,40,48,64,96,128,256)
$buffer = [System.IO.MemoryStream]::new()
$ico = [System.IO.BinaryWriter]::new($buffer)
try {
    $ico.Write([uint16]0)
    $ico.Write([uint16]1)
    $ico.Write([uint16]$sizes.Count)
    $offset = 6 + $sizes.Count*16
    foreach ($size in $sizes) {
        $bitmap = New-HindsightBitmap $size
        $frame = [System.IO.MemoryStream]::new()
        $pixels = [System.IO.BinaryWriter]::new($frame)
        try {
            Write-HindsightFrame $pixels $bitmap
            $dimension = [byte]($size % 256)
            $ico.Write([byte[]]@($dimension,$dimension,0,0))
            $ico.Write([uint16]1)
            $ico.Write([uint16]32)
            $ico.Write([int]$frame.Length)
            $ico.Write([int]$offset)
            $next = $buffer.Position
            $buffer.Position = $offset
            $ico.Write($frame.ToArray())
            $offset = $buffer.Position
            $buffer.Position = $next
        } finally {
            $pixels.Dispose()
            $bitmap.Dispose()
        }
    }
    [System.IO.File]::WriteAllBytes((Join-Path $PSScriptRoot 'Hindsight.ico'), $buffer.ToArray())
} finally { $ico.Dispose() }
