import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// Release signing: set FLIPDESK_KEYSTORE (path), FLIPDESK_KEYSTORE_PASSWORD, FLIPDESK_KEY_ALIAS,
// FLIPDESK_KEY_PASSWORD (env or android/keystore.properties). Without them the release
// build is signed with the debug key so it still installs for testing.
val ks = Properties().apply {
    val f = rootProject.file("keystore.properties")
    if (f.exists()) f.inputStream().use { load(it) }
}
fun secret(name: String): String? = System.getenv(name) ?: ks.getProperty(name)

android {
    namespace = "com.smlresale.flipdesk"
    compileSdk = 36

    defaultConfig {
        applicationId = "com.smlresale.flipdesk"
        minSdk = 26
        targetSdk = 36
        // one version for the whole repo: /VERSION (e.g. 1.8.0 → versionCode 10800)
        val ver = System.getenv("FLIPDESK_VERSION") ?: rootProject.file("../../VERSION").readText().trim()
        val (maj, min, pat) = ver.split(".").map { it.takeWhile(Char::isDigit).toIntOrNull() ?: 0 } + listOf(0, 0, 0)
        versionCode = maj * 10000 + min * 100 + pat
        versionName = ver
    }

    signingConfigs {
        create("release") {
            val path = secret("FLIPDESK_KEYSTORE")
            if (path != null) {
                storeFile = file(path)
                storePassword = secret("FLIPDESK_KEYSTORE_PASSWORD")
                keyAlias = secret("FLIPDESK_KEY_ALIAS")
                keyPassword = secret("FLIPDESK_KEY_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = if (secret("FLIPDESK_KEYSTORE") != null) signingConfigs.getByName("release")
                            else signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }

    sourceSets["main"].assets.srcDir(layout.buildDirectory.dir("generated/www-assets"))
}

// The UI is the shared client in ../../shared-app (same files as the Windows app).
val copyWebApp by tasks.registering(Sync::class) {
    from(rootProject.file("../shared-app")) {
        exclude("*.go")
    }
    into(layout.buildDirectory.dir("generated/www-assets/www"))
}
tasks.named("preBuild") { dependsOn(copyWebApp) }
