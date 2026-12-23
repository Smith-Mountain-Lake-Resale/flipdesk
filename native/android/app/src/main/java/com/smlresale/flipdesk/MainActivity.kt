package com.smlresale.flipdesk

import android.Manifest
import android.annotation.SuppressLint
import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.MediaStore
import android.view.View
import android.view.ViewGroup
import android.view.WindowInsets
import android.widget.FrameLayout
import android.window.OnBackInvokedCallback
import android.window.OnBackInvokedDispatcher
import android.webkit.PermissionRequest
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import org.json.JSONObject
import java.io.File
import java.io.IOException

/**
 * FlipDesk for Android: the shared offline app (assets/www, from client-web/)
 * in a WebView. The page is served from https://appassets.androidplatform.net so
 * its IndexedDB (your offline copy) has a stable, secure origin.
 */
class MainActivity : Activity() {
    private lateinit var web: WebView
    private lateinit var root: FrameLayout
    private var pendingPermission: PermissionRequest? = null
    private var fileCallback: ValueCallback<Array<Uri>>? = null
    private var cameraUri: Uri? = null
    private var loaded = false
    private var pendingLink: String? = null

    companion object {
        const val HOST = "appassets.androidplatform.net"
        const val START = "https://$HOST/index.html"
        private const val REQ_CAMERA_PERMISSION = 10
        private const val REQ_FILE = 11
        private val MIME = mapOf(
            "html" to "text/html", "js" to "text/javascript", "css" to "text/css", "svg" to "image/svg+xml",
            "png" to "image/png", "json" to "application/json", "txt" to "text/plain", "ico" to "image/x-icon"
        )
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        web = WebView(this)
        web.setBackgroundColor(Color.TRANSPARENT)
        // WebView ignores its own padding when drawing the page, so the system-bar insets go on a
        // plain container around it instead (Android 15 draws every app edge to edge).
        root = FrameLayout(this)
        root.addView(web, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        setContentView(root)
        applyInsets()

        val s = web.settings
        s.javaScriptEnabled = true
        s.domStorageEnabled = true
        s.mediaPlaybackRequiresUserGesture = false
        s.allowFileAccess = false
        s.allowContentAccess = true
        s.cacheMode = WebSettings.LOAD_NO_CACHE
        s.setSupportZoom(false)
        s.textZoom = 100

        web.addJavascriptInterface(NativeBridge(this, web), "FlipDeskAndroid")
        web.setWebViewClient(AppClient())
        web.setWebChromeClient(Chrome())

        pendingLink = intent?.dataString?.takeIf { it.startsWith("flipdesk://") }
        if (savedInstanceState != null) web.restoreState(savedInstanceState) else web.loadUrl(START)
    }

    /** Keep the page clear of the status bar, navigation bar and keyboard (edge-to-edge on Android 15+). */
    private fun applyInsets() {
        root.setOnApplyWindowInsetsListener { v: View, insets: WindowInsets ->
            if (Build.VERSION.SDK_INT >= 30) {
                val bars = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.ime() or WindowInsets.Type.displayCutout())
                v.setPadding(bars.left, bars.top, bars.right, bars.bottom)
                WindowInsets.CONSUMED          // the page is already clear of the bars: CSS safe-area insets stay 0
            } else {
                @Suppress("DEPRECATION")
                v.setPadding(insets.systemWindowInsetLeft, insets.systemWindowInsetTop, insets.systemWindowInsetRight, insets.systemWindowInsetBottom)
                @Suppress("DEPRECATION")
                insets.consumeSystemWindowInsets()
            }
        }
        root.requestApplyInsets()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        web.saveState(outState)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        val link = intent.dataString ?: return
        if (link.startsWith("flipdesk://")) deliverLink(link)
    }

    private fun deliverLink(link: String) {
        if (!loaded) { pendingLink = link; return }
        web.evaluateJavascript("window.__fdDeepLink && window.__fdDeepLink(${JSONObject.quote(link)});", null)
    }

    // Back goes through the app's own screens first. Android 13+ (and always when targeting Android 16)
    // uses OnBackInvokedCallback; it's registered only while there's a page to go back to, so on the
    // first screen Back leaves the app with the system's predictive-back animation.
    private var backCallback: OnBackInvokedCallback? = null

    fun updateBackHandling() {
        if (Build.VERSION.SDK_INT < 33) return
        val want = web.canGoBack()
        val cb = backCallback
        if (want && cb == null) {
            val c = OnBackInvokedCallback {
                if (web.canGoBack()) web.goBack()
                updateBackHandling()
            }
            onBackInvokedDispatcher.registerOnBackInvokedCallback(OnBackInvokedDispatcher.PRIORITY_DEFAULT, c)
            backCallback = c
        } else if (!want && cb != null) {
            onBackInvokedDispatcher.unregisterOnBackInvokedCallback(cb)
            backCallback = null
        }
    }

    @Deprecated("Activity back handling (Android 12 and older)")
    override fun onBackPressed() {
        if (web.canGoBack()) web.goBack() else @Suppress("DEPRECATION") super.onBackPressed()
    }

    fun openExternal(url: String) {
        try {
            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
        } catch (e: ActivityNotFoundException) { /* no browser */ }
    }

    // ------------------------------------------------------------ serving the bundled app
    private inner class AppClient : WebViewClient() {
        override fun doUpdateVisitedHistory(view: WebView, url: String?, isReload: Boolean) {
            super.doUpdateVisitedHistory(view, url, isReload)
            updateBackHandling()      // the app's screens are #routes, so this runs on every screen change
        }

        override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse? {
            val url = request.url
            if (url.host != HOST) return null // server requests go through the bridge, images may load directly
            var path = url.path?.trimStart('/') ?: ""
            if (path.isEmpty()) path = "index.html"
            if (path.contains("..")) return notFound()
            return try {
                val stream = assets.open("www/$path")
                val mime = MIME[path.substringAfterLast('.', "").lowercase()] ?: "application/octet-stream"
                WebResourceResponse(mime, "utf-8", stream).apply {
                    responseHeaders = mapOf("Cache-Control" to "no-cache")
                }
            } catch (e: IOException) {
                notFound()
            }
        }

        private fun notFound() = WebResourceResponse("text/plain", "utf-8", 404, "Not Found", emptyMap(), "".byteInputStream())

        override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
            val url = request.url
            if (url.host == HOST) return false
            if (url.scheme == "flipdesk") { deliverLink(url.toString()); return true }
            openExternal(url.toString())
            return true
        }

        override fun onPageFinished(view: WebView, url: String) {
            loaded = true
            pendingLink?.let { pendingLink = null; deliverLink(it) }
        }
    }

    // ------------------------------------------------------------ camera (QR scanning) and photo picking
    private inner class Chrome : WebChromeClient() {
        override fun onPermissionRequest(request: PermissionRequest) {
            if (request.origin.host != HOST || !request.resources.contains(PermissionRequest.RESOURCE_VIDEO_CAPTURE)) {
                request.deny(); return
            }
            if (checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                request.grant(arrayOf(PermissionRequest.RESOURCE_VIDEO_CAPTURE))
            } else {
                pendingPermission = request
                requestPermissions(arrayOf(Manifest.permission.CAMERA), REQ_CAMERA_PERMISSION)
            }
        }

        override fun onShowFileChooser(view: WebView, callback: ValueCallback<Array<Uri>>, params: FileChooserParams): Boolean {
            fileCallback?.onReceiveValue(null)
            fileCallback = callback
            val pick = params.createIntent()
            val intents = mutableListOf<Intent>()
            val wantsImage = params.acceptTypes.any { it.startsWith("image") }
            if (wantsImage && checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                val name = "photo-${System.currentTimeMillis()}.jpg"
                File(cacheDir, "camera").mkdirs()
                val uri = CameraFileProvider.uriFor("$packageName.camera", name)
                cameraUri = uri
                intents.add(Intent(MediaStore.ACTION_IMAGE_CAPTURE).apply {
                    putExtra(MediaStore.EXTRA_OUTPUT, uri)
                    addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION or Intent.FLAG_GRANT_READ_URI_PERMISSION)
                })
            } else {
                cameraUri = null
                if (wantsImage) requestPermissions(arrayOf(Manifest.permission.CAMERA), REQ_CAMERA_PERMISSION)
            }
            val chooser = Intent.createChooser(pick, "Add a photo")
            chooser.putExtra(Intent.EXTRA_INITIAL_INTENTS, intents.toTypedArray())
            return try {
                @Suppress("DEPRECATION")
                startActivityForResult(if (params.isCaptureEnabled && intents.isNotEmpty()) intents[0] else chooser, REQ_FILE)
                true
            } catch (e: ActivityNotFoundException) {
                fileCallback = null
                false
            }
        }
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != REQ_CAMERA_PERMISSION) return
        val req = pendingPermission ?: return
        pendingPermission = null
        if (grantResults.firstOrNull() == PackageManager.PERMISSION_GRANTED) {
            req.grant(arrayOf(PermissionRequest.RESOURCE_VIDEO_CAPTURE))
        } else {
            req.deny()
        }
    }

    @Deprecated("Activity results")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        @Suppress("DEPRECATION")
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode != REQ_FILE) return
        val cb = fileCallback ?: return
        fileCallback = null
        if (resultCode != RESULT_OK) { cb.onReceiveValue(null); return }
        val picked = data?.data
        val camera = cameraUri
        val result: Array<Uri>? = when {
            picked != null -> arrayOf(picked)
            data?.clipData != null -> Array(data.clipData!!.itemCount) { i -> data.clipData!!.getItemAt(i).uri }
            camera != null && File(File(cacheDir, "camera"), camera.lastPathSegment ?: "").length() > 0 -> arrayOf(camera)
            else -> null
        }
        cb.onReceiveValue(result)
    }
}
