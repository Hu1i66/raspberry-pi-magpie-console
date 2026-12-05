# Forward authenticated remote route metadata to the Pi display.
$ErrorActionPreference = 'Stop'
$recentFrame = $null
$sentAt = [datetime]::MinValue
$ssh = $null
$key = Join-Path $PSScriptRoot 'display-key'
$knownHosts = Join-Path $PSScriptRoot 'known_hosts'
$fields = @('id','seq','callerKeyName','model','effort','agent','provider','contentAt','done','status','time','ms')

try {
    while ($true) {
        try {
            if (!$ssh -or $ssh.HasExited) {
                if ($ssh) { $ssh.Dispose() }
                $start = New-Object System.Diagnostics.ProcessStartInfo
                $start.FileName = (Get-Command ssh.exe -ErrorAction Stop).Source
                $start.Arguments = "-T -o BatchMode=yes -o IdentitiesOnly=yes -o ConnectTimeout=4 -o ServerAliveInterval=5 -o ServerAliveCountMax=2 -o StrictHostKeyChecking=yes -o UserKnownHostsFile=`"$knownHosts`" -i `"$key`" pi@192.0.2.10 display-workstation"
                $start.UseShellExecute = $false
                $start.RedirectStandardInput = $true
                $ssh = [System.Diagnostics.Process]::Start($start)
                $recentFrame = $null
            }

            $raw = & curl.exe -q --noproxy '*' --interface 127.0.0.1 --max-time 2 --silent --fail 'http://192.0.2.12:3426/v1/magpie/trace'
            if ($LASTEXITCODE -ne 0) { throw 'Local trace unavailable' }
            $trace = ($raw -join "`n") | ConvertFrom-Json -ErrorAction Stop
            $routes = @($trace.routes | Where-Object callerKeyName |
                Sort-Object -Property @{Expression={ -not $_.done };Descending=$true}, @{Expression='seq';Descending=$true} |
                Select-Object -First 8 -Property $fields)
            $frame = ConvertTo-Json -InputObject @{pid=$trace.pid; routes=$routes} -Depth 4 -Compress
            $now = [datetime]::UtcNow
            if ($frame -ne $recentFrame -or ($now - $sentAt).TotalSeconds -ge 3) {
                $bytes = [Text.Encoding]::UTF8.GetBytes($frame + "`n")
                if ($bytes.Length -le 8192) {
                    $ssh.StandardInput.BaseStream.Write($bytes, 0, $bytes.Length)
                    $ssh.StandardInput.BaseStream.Flush()
                    $recentFrame = $frame
                    $sentAt = $now
                }
            }
        } catch {
            Start-Sleep -Seconds 2
        }
        Start-Sleep -Milliseconds 700
    }
} finally {
    if ($ssh) {
        if (!$ssh.HasExited) { $ssh.StandardInput.Close() }
        $ssh.Dispose()
    }
}
