foreach ($f in @('package-all.ps1','copy-backend.ps1','main.js','preload.js','electron-builder.yml')) {
  $p = Join-Path 'D:\SmartKBS\desktop' $f
  if (-not (Test-Path $p)) { continue }
  $b = [System.IO.File]::ReadAllBytes($p)
  $crlf = 0; $lf = 0
  for ($i = 0; $i -lt $b.Length; $i++) { if ($b[$i] -eq 10) { $lf++; if ($i -gt 0 -and $b[$i-1] -eq 13) { $crlf++ } } }
  Write-Host ("{0,-22} LF={1,-5} CRLF={2,-5} => {3}" -f $f, $lf, $crlf, $(if ($crlf -eq $lf) {'全 CRLF'} elseif ($crlf -eq 0) {'全 LF'} else {'混合'}))
}
