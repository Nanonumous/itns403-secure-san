# ITNS403 one-time access bootstrap (run by the student in PowerShell).
# Installs the project automation public key and a TEMPORARY sudoers drop-in
# (/etc/sudoers.d/99-itns403-temp, removed at project end). You type the
# passwords yourself; nothing is stored.
$key  = "$env:USERPROFILE\.ssh\itns403_ed25519"
$pub  = (Get-Content "$key.pub" -Raw).Trim()
$hosts = @(
  @{ U = 'nasr'; H = '192.168.89.138'; N = 'SAN client'  },
  @{ U = 'nasr'; H = '192.168.89.139'; N = 'SAN storage' },
  @{ U = 'kali'; H = '192.168.89.133'; N = 'Kali'        }
)
foreach ($h in $hosts) {
  $u = $h.U
  $cmd = "mkdir -p ~/.ssh && chmod 700 ~/.ssh && touch ~/.ssh/authorized_keys && (grep -qF '$pub' ~/.ssh/authorized_keys || echo '$pub' >> ~/.ssh/authorized_keys) && chmod 600 ~/.ssh/authorized_keys && echo '$u ALL=(ALL) NOPASSWD:ALL' | sudo tee /etc/sudoers.d/99-itns403-temp >/dev/null && sudo chmod 440 /etc/sudoers.d/99-itns403-temp && sudo visudo -cf /etc/sudoers.d/99-itns403-temp && echo BOOTSTRAP_OK_`$(hostname)"
  Write-Host "`n=== $($h.N) ($u@$($h.H)) - enter the SSH password if asked, then the sudo password ===" -ForegroundColor Cyan
  ssh -t -o StrictHostKeyChecking=accept-new -i $key $u@$($h.H) $cmd
}

# Temporary: let pfSense (WAN 192.168.89.140) fetch pf_bootstrap.php from Kali:8000 (rule removed later)
ssh -i $key kali@192.168.89.133 "sudo -n ufw allow from 192.168.89.140 to 192.168.89.133 port 8000 proto tcp comment itns403-temp-bootstrap && echo KALI_UFW_TEMP_OK"
Write-Host "`nDone. Now do the pfSense console step." -ForegroundColor Green
