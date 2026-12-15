# copy_plotly.ps1 — локальный plotly.min.js БЕЗ интернета (копия из pip-пакета plotly)
$dst = "C:\Users\vvmit\Documents\Биржа\screener_moex\spread_chart\frontend"
New-Item -ItemType Directory -Force $dst | Out-Null
$pkg = & python -c "import plotly,os;print(os.path.join(os.path.dirname(plotly.__file__),'package_data','plotly.min.js'))"
if (-not (Test-Path $pkg)) { Write-Host "plotly в python не найден: pip install plotly" -ForegroundColor Red; exit 1 }
Copy-Item $pkg "$dst\plotly.min.js" -Force
$len = (Get-Item "$dst\plotly.min.js").Length
Write-Host "plotly.min.js: $len байт (источник: $pkg)"
if ($len -lt 100000) { Write-Host "ПОДОЗРИТЕЛЬНО МАЛ" -ForegroundColor Red } else { Write-Host "OK - перезапусти streamlit" -ForegroundColor Green }
