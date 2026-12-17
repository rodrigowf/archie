package com.assistant.core.network

/**
 * Throwaway PKI generated once for these tests — a self-signed "Test CA", a server certificate
 * for 10.0.0.1 and a client certificate in a PKCS#12 bundle using the same antique 3DES/SHA-1
 * encryption `archie_pki.py` emits for Android 5. None of this is Archie's real CA; these keys
 * exist only here and are deliberately committed so the tests need no fixtures on disk.
 */
internal object PkiFixtures {
    const val P12_PASSWORD = "testpass"

    val caPem: ByteArray = """-----BEGIN CERTIFICATE-----
MIICyDCCAbCgAwIBAgIUA9h2kCvcbgutEl4ksB6N8UQHpxswDQYJKoZIhvcNAQEL
BQAwEjEQMA4GA1UEAwwHVGVzdCBDQTAeFw0yNjEyMTYwNzAwMjJaFw0zNjEyMTQw
NzAwMjJaMBIxEDAOBgNVBAMMB1Rlc3QgQ0EwggEiMA0GCSqGSIb3DQEBAQUAA4IB
DwAwggEKAoIBAQDUXJoX92nJXfLYKVoXwTzYJZDNqdkErDOVz2xzSqqsvGNoZs6s
5c7u8w4AtGK0RDhuygG88ayYlwJb3s0MdAAw5tDT+95fH4pJo/HQlWCdtMIbCk1p
Oe8Ca74FBMumCjzIwo2oYDNoYULBzrEpbPfcrJRRTrT1YF2EswMr4NVHOTD04cu9
gWq+TR5wzWP7hbH4aT2tTFw8yYehxh34Qmtu6WlcqOwtqmj3wugbRiyGq4dLO2b5
AWhd6iBLibOMIhPdG3Kymx5a/OyXG+1ipjdKtX9dF0IadD76pTn3o+R2uNJGJ8Xd
OWFmyBGKIzVwL2gghG/GF0iWB4P4yCKb2ZEVAgMBAAGjFjAUMBIGA1UdEwEB/wQI
MAYBAf8CAQAwDQYJKoZIhvcNAQELBQADggEBANBrdQAV7mCJjzoa8DGomWPaSOHE
XLpWX2rsvNa5gDnjtCbt7yuAfWgmWmEZxt3qOZ/v1xDeijpK7DPGz8vHehNhvBNH
RcLCtXcl6J1l/Srr7gECt1nI/5P6mN6v9V9KAZ6ujshyJnUBXwcdEOmVjiQu53Zk
8iKa9uXikWARA16WROE9PkxCF7UXeUgXzPOCjMjHpQUwKPozD/4vFYctE0MaYM8l
hwIVD9oRqz7SYi8IEFkk48qQab+zmAITK+Uaq33HU2CxZ10OlV/tPDbGTgij3q6f
brw1I0NKFXsn/KdbLtV/KbcU0+KR6dBWxnKkwLNx0inMPaBgSL7NcGgqILc=
-----END CERTIFICATE-----
""".toByteArray()

    val serverPem: ByteArray = """-----BEGIN CERTIFICATE-----
MIIC6TCCAdGgAwIBAgIUCRe75816c0zAatVaqvisnROyJMgwDQYJKoZIhvcNAQEL
BQAwEjEQMA4GA1UEAwwHVGVzdCBDQTAeFw0yNjEyMTYwNzAwMjJaFw0zNjEyMTQw
NzAwMjJaMBMxETAPBgNVBAMMCDEwLjAuMC4xMIIBIjANBgkqhkiG9w0BAQEFAAOC
AQ8AMIIBCgKCAQEA4nB3t505tnnDdUXhizN+pxvu0AjDvcicvJqpJX5uuv0WNo2f
nA3Mpl/fyC1rvbKiIgM5XR9kDpqyGB9PNNiv35fSVO4iBQErcVxPiFIwkFLGI3jM
SwVpYlPsErNQsi00gqrVBCKX1GSFJWZoCR0n0NY7ymJQ2aC5C6dTGjIsq4RgVUKX
Pkmb9iM2jWcI9NvVFYDBjXlaWDJtIpWrHeGMe+tIjpvPUssTHkxxB9dMeoh06zNO
kxHrNVIY2/n8kjBAwePCyQIibdEAqZzCMdM2HlYfaPs9CLI5pzbZGK3Mr6s2xpkB
SWvCfT04zv8Dl622wkOFx00iUFvnGJ6+vEqUCQIDAQABozYwNDAMBgNVHRMBAf8E
AjAAMBMGA1UdJQQMMAoGCCsGAQUFBwMBMA8GA1UdEQQIMAaHBAoAAAEwDQYJKoZI
hvcNAQELBQADggEBAD+rvFrMZAhdssD8ls5SLD9GavJK66404BfvKD7yOB5WoVTi
5BuspP4o5OvPDKq5BqSFtf4p0gadFNKh6NkuMl31O6eKVGIxrfHTWicXPgeKW/pW
7pi1wxLRLgDu+0GOTwIqL5n5feoOaES3s2PTkFuD2c8mxmRtolULXpemWogtNx4D
Bc4ycIbW0MCBUWjDauzsatdDXdLe949bsetmuTatqU+HBjUFHgGvdMx6CXWzFHbJ
OpRnIBWvRnqO/ddyva5NRBCs2IJvrjiGEMrT67HJjI/6IUJX6wPP+3ZFZa4DWseC
4/N8fHxKdkO0g42idnFm3MzMVN9DPAoKU6OgPYw=
-----END CERTIFICATE-----
""".toByteArray()

    /** Base64 because it is binary; decoded by the tests. */
    const val CLIENT_P12_BASE64: String =
        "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"
}
