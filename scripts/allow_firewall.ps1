# Allow local LAN / Tailscale devices (phone) to reach DailyWeb port 18765
# Run as Administrator once if your phone cannot open http://<PC_IP>:18765 over Wi-Fi.
$ruleName = "DailyWeb Local Homepage (Port 18765)"
if (-not (Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule `
        -DisplayName $ruleName `
        -Direction Inbound `
        -Protocol TCP `
        -LocalPort 18765 `
        -Profile Private,Domain `
        -Action Allow | Out-Null
    Write-Host "已放行 Windows 防火墙私有网络 TCP 18765 端口，手机现可直接访问。" -ForegroundColor Green
} else {
    Write-Host "防火墙规则已存在。" -ForegroundColor Cyan
}
