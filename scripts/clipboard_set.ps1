# scripts/clipboard_set.ps1 - 테스트용 클립보드 설정 (scripts/test_webview_paste_functional.py 가 사용). 실행하면 현재 클립보드 내용이 바뀐다.
# 사용: powershell -STA -File clipboard_set.ps1 text | image <png 경로> | probe
param([string]$Mode = "probe", [string]$Path = "")
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
try {
    if ($Mode -eq "probe") {
        [System.Windows.Forms.Clipboard]::SetText("ut-clip-probe-123")
        "set ok; read back: " + [System.Windows.Forms.Clipboard]::GetText()
    } elseif ($Mode -eq "text") {
        [System.Windows.Forms.Clipboard]::SetText("붙여넣기 텍스트 테스트 paste-text-ok 12345")
        "text set"
    } elseif ($Mode -eq "image") {
        # Win+Shift+S 와 비슷하게 PNG 와 비트맵(DIB) 형식을 함께 넣는다
        if (-not (Test-Path $Path)) { throw "no file: $Path" }
        $bmp = New-Object System.Drawing.Bitmap($Path)
        $png = New-Object System.IO.MemoryStream
        $bmp.Save($png, [System.Drawing.Imaging.ImageFormat]::Png)
        $data = New-Object System.Windows.Forms.DataObject
        $data.SetData("PNG", $false, $png)
        $data.SetImage($bmp)
        [System.Windows.Forms.Clipboard]::SetDataObject($data, $true)
        $check = [System.Windows.Forms.Clipboard]::GetDataObject()
        if ($check) { "image set: " + ($check.GetFormats() -join ",") } else { "image set (formats unreadable)" }
    }
} catch {
    "failed: " + $_.Exception.Message
}
