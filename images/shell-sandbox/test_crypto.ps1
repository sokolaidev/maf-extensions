using namespace System.Net.Security
using namespace System.Net.Sockets
using namespace System.Security.Cryptography
using namespace System.Security.Cryptography.X509Certificates

$ErrorActionPreference = 'Stop'
$rsa = [RSA]::Create(2048)
$hash = [HashAlgorithmName]::SHA256
$padding = [RSASignaturePadding]::Pkcs1
$data = [Text.Encoding]::UTF8.GetBytes('offline signature probe')
$signature = $rsa.SignData($data, $hash, $padding)
if (!$rsa.VerifyData($data, $signature, $hash, $padding)) { throw 'Signature rejected' }
$data[0]++
if ($rsa.VerifyData($data, $signature, $hash, $padding)) { throw 'Tampered data accepted' }

$request = [CertificateRequest]::new('CN=localhost', $rsa, $hash, $padding)
$san = [SubjectAlternativeNameBuilder]::new()
$san.AddDnsName('localhost')
$request.CertificateExtensions.Add($san.Build())
$now = [DateTimeOffset]::UtcNow
$cert = $request.CreateSelfSigned($now.AddMinutes(-1), $now.AddMinutes(5))
# Trust only this ephemeral certificate and let SslStream validate the peer name.
$policy = [X509ChainPolicy]::new()
$policy.TrustMode = [X509ChainTrustMode]::CustomRootTrust
$policy.RevocationMode = [X509RevocationMode]::NoCheck
[void]$policy.CustomTrustStore.Add($cert)
$options = [SslClientAuthenticationOptions]::new()
$options.TargetHost = 'localhost'
$options.CertificateChainPolicy = $policy
$listener = [TcpListener]::new([Net.IPAddress]::Loopback, 0)
$listener.Start()
try {
    $peer = [TcpClient]::new()
    $peer.Connect($listener.LocalEndpoint)
    $accepted = $listener.AcceptTcpClient()
    $server = [SslStream]::new($accepted.GetStream())
    $client = [SslStream]::new($peer.GetStream())
    $tasks = [Threading.Tasks.Task[]]@(
        $server.AuthenticateAsServerAsync($cert)
        $client.AuthenticateAsClientAsync($options)
    )
    $timeout = [TimeSpan]::FromSeconds(10)
    $first = [Threading.Tasks.Task]::WhenAny($tasks).WaitAsync($timeout).GetAwaiter().GetResult()
    [void]$first.GetAwaiter().GetResult()
    [void][Threading.Tasks.Task]::WhenAll($tasks).WaitAsync($timeout).GetAwaiter().GetResult()
    if (!$client.IsEncrypted -or !$server.IsEncrypted) { throw 'TLS handshake failed' }
    $protocol = $client.SslProtocol.ToString()
} finally {
    $listener.Stop()
    foreach ($item in $client, $server, $peer, $accepted, $cert, $rsa) {
        if ($null -ne $item) { $item.Dispose() }
    }
}

$libraries = [IO.File]::ReadAllLines('/proc/self/maps') |
    Where-Object { $_ -match '/lib(ssl|crypto)\.so\.' } |
    ForEach-Object { [IO.Path]::GetFileName($_) } | Sort-Object -Unique

# Include bundled and unowned libraries, skipping only the container's virtual filesystems.
$roots = Get-ChildItem -LiteralPath / -Force | Where-Object { $_.Name -notin 'dev', 'proc', 'sys' }
$directories = $roots | Where-Object { $_.PSIsContainer -and !$_.LinkType }
$legacy = @($roots.Name -match '^lib(ssl|crypto)\.so\.3(\.|$)')
$legacy += Get-ChildItem -LiteralPath $directories.FullName -Recurse -Force -Filter 'lib*.so.3*' |
    Where-Object { $_.Name -match '^lib(ssl|crypto)\.so\.3(\.|$)' } |
    ForEach-Object FullName
if ($legacy.Count) { throw "OpenSSL 3 libraries remain in the image: $legacy" }
$python = & python3 -I -B -c 'import ssl; assert ssl.HAS_PSK and ssl.OPENSSL_VERSION_INFO[0] == 4; print(ssl.OPENSSL_VERSION)'
if ($LASTEXITCODE -ne 0) { throw 'Python SSL check failed' }
@{
    powerShell = $PSVersionTable.PSVersion.ToString()
    signatureVerified = $true
    tls = $protocol
    libraries = @($libraries)
    legacyLibraries = @($legacy)
    pythonSSL = $python
} | ConvertTo-Json -Compress
