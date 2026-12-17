package com.assistant.core.network

import java.security.cert.CertificateException
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate
import java.util.Base64
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Archie's private CA as an extra trust anchor, and client certificates for mutual TLS —
 * the two halves of the public (non-tailnet) door. See [ArchiePki].
 */
class ArchiePkiTest {

    private val clientBundle: ByteArray = Base64.getDecoder().decode(
        PkiFixtures.CLIENT_P12_BASE64.replace("\n", "").replace(" ", "")
    )
    private val password = PkiFixtures.P12_PASSWORD.toCharArray()

    private fun serverChain(): Array<X509Certificate> {
        val factory = CertificateFactory.getInstance("X.509")
        return arrayOf(
            factory.generateCertificate(PkiFixtures.serverPem.inputStream()) as X509Certificate
        )
    }

    // ------------------------------------------------------------------ the CA anchor

    @Test
    fun `trust manager accepts the CA it was given`() {
        val tm = ArchiePki.trustManagerFor(PkiFixtures.caPem)
        val issuers = tm.acceptedIssuers.map { it.subjectX500Principal.name }
        assertTrue("expected the test CA among $issuers", issuers.any { it.contains("Test CA") })
    }

    @Test
    fun `a chain signed by the CA validates`() {
        val tm = ArchiePki.trustManagerFor(PkiFixtures.caPem)
        tm.checkServerTrusted(serverChain(), "RSA")   // must not throw
    }

    @Test
    fun `junk in place of a PEM is rejected rather than trusting nothing silently`() {
        // CertificateFactory rejects unparseable input itself (CertificateException); the
        // `require` in trustManagerFor catches the subtler case of input that parses but
        // yields no certificates. Either way the failure must be loud, never an empty
        // trust manager that quietly refuses every connection later.
        assertThrows(Exception::class.java) {
            ArchiePki.trustManagerFor("not a certificate".toByteArray())
        }
    }

    // --------------------------------------------------------- the client certificate

    @Test
    fun `key managers load the legacy PKCS12 that Android 5 can read`() {
        val managers = ArchiePki.keyManagersFor(clientBundle, password)
        assertTrue("expected at least one key manager", managers.isNotEmpty())
    }

    @Test
    fun `the bundle reports which device it belongs to`() {
        assertEquals("test-device", ArchiePki.identityName(clientBundle, password))
    }

    @Test
    fun `the wrong passphrase does not silently yield an empty identity`() {
        assertThrows(Exception::class.java) {
            ArchiePki.keyManagersFor(clientBundle, "wrong".toCharArray())
        }
    }

    // ------------------------------------------------------- composition in TrustStore

    @Test
    fun `TrustStore accepts the private CA when it is supplied`() {
        val store = TrustStore(
            pins = MemoryPinStore(),
            system = RejectingTrustManager,
            archieCa = ArchiePki.trustManagerFor(PkiFixtures.caPem),
        )
        store.trustManager("10.0.0.1:443").checkServerTrusted(serverChain(), "RSA")
    }

    @Test
    fun `TrustStore still refuses the same chain when no private CA is supplied`() {
        val store = TrustStore(pins = MemoryPinStore(), system = RejectingTrustManager)
        assertThrows(UntrustedServerCertificateException::class.java) {
            store.trustManager("10.0.0.1:443").checkServerTrusted(serverChain(), "RSA")
        }
    }

    @Test
    fun `the private CA does not displace system trust`() {
        // System trust is consulted first and wins; the CA is purely additive.
        val store = TrustStore(
            pins = MemoryPinStore(),
            system = AcceptingTrustManager,
            archieCa = ArchiePki.trustManagerFor(PkiFixtures.caPem),
        )
        store.trustManager("anything:443").checkServerTrusted(serverChain(), "RSA")
        assertNotNull(store.trustManager("anything:443").acceptedIssuers)
    }

    @Test
    fun `accepted issuers include both system and private anchors`() {
        val store = TrustStore(
            pins = MemoryPinStore(),
            system = RejectingTrustManager,
            archieCa = ArchiePki.trustManagerFor(PkiFixtures.caPem),
        )
        val names = store.trustManager("x:443").acceptedIssuers.map { it.subjectX500Principal.name }
        assertTrue("expected the test CA among $names", names.any { it.contains("Test CA") })
    }

    private object RejectingTrustManager : javax.net.ssl.X509TrustManager {
        override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) =
            throw CertificateException("no system trust in this test")
        override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) =
            throw CertificateException("no system trust in this test")
        override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
    }

    private object AcceptingTrustManager : javax.net.ssl.X509TrustManager {
        override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) = Unit
        override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) = Unit
        override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
    }
}
