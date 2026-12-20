package com.smlresale.flipdesk

import android.content.Context
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.util.Base64
import android.webkit.JavascriptInterface
import android.webkit.WebView
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.SocketTimeoutException
import java.net.URI
import java.net.UnknownHostException
import java.security.KeyStore
import java.security.MessageDigest
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.util.concurrent.Executors
import javax.net.ssl.HostnameVerifier
import javax.net.ssl.HttpsURLConnection
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLHandshakeException
import javax.net.ssl.TrustManager
import javax.net.ssl.TrustManagerFactory
import javax.net.ssl.X509TrustManager

/**
 * window.FlipDeskAndroid - the native half of client-web/js/api.js.
 * Requests run here (not in the WebView), so there are no CORS or mixed-content
 * problems, and a self-signed FlipDesk Server can be trusted on first use.
 */
class NativeBridge(private val context: Context, private val web: WebView) {
    private val pool = Executors.newFixedThreadPool(4)
    private val main = Handler(Looper.getMainLooper())
    private val pins = context.getSharedPreferences("trusted_servers", Context.MODE_PRIVATE)

    // ------------------------------------------------------------ info
    @JavascriptInterface
    fun info(): String {
        val name = Settings.Global.getString(context.contentResolver, "device_name")
            ?: "${Build.MANUFACTURER} ${Build.MODEL}".trim()
        return JSONObject()
            .put("platform", "android")
            .put("app_version", appVersion())
            .put("device_name", name)
            .toString()
    }

    private fun appVersion(): String = try {
        context.packageManager.getPackageInfo(context.packageName, 0).versionName ?: "1.0.0"
    } catch (e: Exception) {
        "1.0.0"
    }

    @JavascriptInterface
    fun openExternal(url: String): Boolean {
        if (!url.startsWith("http://") && !url.startsWith("https://")) return false
        main.post { (context as? MainActivity)?.openExternal(url) }
        return true
    }

    // ------------------------------------------------------------ certificate pinning (trust on first use)
    @JavascriptInterface
    fun trust(host: String, fingerprint: String): Boolean {
        val key = host.lowercase()
        val set = pins.getStringSet(key, emptySet())!!.toMutableSet()
        set.add(fingerprint.uppercase())
        return pins.edit().putStringSet(key, set).commit()
    }

    private fun pinned(host: String, fp: String): Boolean =
        pins.getStringSet(host.lowercase(), emptySet())!!.any { it.equals(fp, ignoreCase = true) }

    private class UntrustedCert(val host: String, val fingerprint: String) : CertificateException("untrusted certificate")

    private fun sha256(cert: X509Certificate): String =
        MessageDigest.getInstance("SHA-256").digest(cert.encoded).joinToString("") { "%02X".format(it) }

    private val systemTrust: X509TrustManager by lazy {
        val tmf = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm())
        tmf.init(null as KeyStore?)
        tmf.trustManagers.filterIsInstance<X509TrustManager>().first()
    }

    private fun tlsFor(conn: HttpsURLConnection, host: String) {
        val tm = object : X509TrustManager {
            override fun checkClientTrusted(chain: Array<X509Certificate>, authType: String) =
                systemTrust.checkClientTrusted(chain, authType)

            override fun checkServerTrusted(chain: Array<X509Certificate>, authType: String) {
                try {
                    systemTrust.checkServerTrusted(chain, authType)
                } catch (e: CertificateException) {
                    val fp = sha256(chain[0])
                    if (!pinned(host, fp)) throw UntrustedCert(host, fp)
                }
            }

            override fun getAcceptedIssuers(): Array<X509Certificate> = systemTrust.acceptedIssuers
        }
        val ctx = SSLContext.getInstance("TLS")
        ctx.init(null, arrayOf<TrustManager>(tm), null)
        conn.sslSocketFactory = ctx.socketFactory
        val default = HttpsURLConnection.getDefaultHostnameVerifier()
        conn.hostnameVerifier = HostnameVerifier { h, session ->
            if (default.verify(h, session)) return@HostnameVerifier true
            // a pinned (self-signed) certificate may not list the name/IP used to reach it
            val leaf = session.peerCertificates.firstOrNull() as? X509Certificate
            leaf != null && pinned(host, sha256(leaf))
        }
    }

    // ------------------------------------------------------------ HTTP
    @JavascriptInterface
    fun http(id: String, requestJson: String) {
        pool.execute {
            val result = try {
                doRequest(JSONObject(requestJson))
            } catch (e: Exception) {
                JSONObject().put("status", 0).put("error", e.message ?: e.javaClass.simpleName)
            }
            val js = "window.__fdResolve(${JSONObject.quote(id)}, ${JSONObject.quote(result.toString())});"
            main.post { web.evaluateJavascript(js, null) }
        }
    }

    private fun readAll(input: InputStream?, limit: Int = 64 shl 20): ByteArray {
        if (input == null) return ByteArray(0)
        val out = ByteArrayOutputStream()
        val buf = ByteArray(16 * 1024)
        input.use {
            while (true) {
                val n = it.read(buf)
                if (n < 0) break
                out.write(buf, 0, n)
                if (out.size() > limit) throw IOException("response too large")
            }
        }
        return out.toByteArray()
    }

    private fun doRequest(r: JSONObject): JSONObject {
        val url = URI(r.getString("url")).toURL()
        if (url.protocol != "http" && url.protocol != "https") {
            return JSONObject().put("status", 0).put("error", "invalid server address")
        }
        val conn = url.openConnection() as HttpURLConnection
        val timeout = r.optInt("timeout_ms", 30000).coerceIn(1000, 600000)
        conn.connectTimeout = minOf(timeout, 15000)
        conn.readTimeout = timeout
        conn.requestMethod = r.optString("method", "GET")
        conn.instanceFollowRedirects = true
        conn.setRequestProperty("User-Agent", "FlipDesk-Android/${appVersion()}")
        if (conn is HttpsURLConnection) tlsFor(conn, url.host)
        val headers = r.optJSONObject("headers")
        headers?.keys()?.forEach { k -> conn.setRequestProperty(k, headers.getString(k)) }
        val body: ByteArray? = when {
            r.has("body_b64") && !r.isNull("body_b64") -> Base64.decode(r.getString("body_b64"), Base64.NO_WRAP)
            r.has("body") && !r.isNull("body") -> r.getString("body").toByteArray(Charsets.UTF_8)
            else -> null
        }
        try {
            if (body != null) {
                conn.doOutput = true
                conn.setFixedLengthStreamingMode(body.size)
                conn.outputStream.use { it.write(body) }
            }
            val status = conn.responseCode
            val stream = if (status >= 400) conn.errorStream else conn.inputStream
            val data = readAll(stream)
            val out = JSONObject().put("status", status)
                .put("headers", JSONObject().put("content-type", conn.contentType ?: ""))
            if (r.optString("response") == "base64") out.put("body_b64", Base64.encodeToString(data, Base64.NO_WRAP))
            else out.put("body", String(data, Charsets.UTF_8))
            return out
        } catch (e: SSLHandshakeException) {
            var c: Throwable? = e
            while (c != null && c !is UntrustedCert) c = c.cause
            if (c is UntrustedCert) {
                return JSONObject().put("status", 0).put(
                    "cert",
                    JSONObject().put("untrusted", true).put("fingerprint", c.fingerprint).put("host", c.host)
                )
            }
            return JSONObject().put("status", 0).put("error", "Secure connection failed: ${e.message}")
        } catch (e: UnknownHostException) {
            return JSONObject().put("status", 0).put("error", "Can't find that server name (${url.host})")
        } catch (e: SocketTimeoutException) {
            return JSONObject().put("status", 0).put("error", "The server didn't answer in time")
        } catch (e: IOException) {
            return JSONObject().put("status", 0).put("error", e.message ?: "Network error")
        } finally {
            conn.disconnect()
        }
    }
}
