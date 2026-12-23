import java.util.Properties

// The vHub shell: the kitchen screen's whole app. A full-screen WebView on
// the hub, set as the home screen. All UI is the server's, so the hub
// changes by deploying vHub, not by reinstalling this.
plugins {
    id("com.android.application")
}

// The signing key is never in git: see "signing key" in the README.
val signing = Properties().apply {
    rootProject.file("keystore.properties").takeIf { it.exists() }?.inputStream()?.use { load(it) }
}

android {
    namespace = "com.crowdersoup.vhub"
    compileSdk = 37

    defaultConfig {
        applicationId = "com.crowdersoup.vhub"
        minSdk = 26
        targetSdk = 36
        versionCode = 3
        versionName = "0.3"
        buildConfigField("String", "HUB_URL", "\"https://hub.crowdersoup.com/hub/\"")
    }

    buildFeatures {
        buildConfig = true
    }

    signingConfigs {
        // One fixed key, so a rebuilt shell installs over the old one.
        if (!signing.isEmpty) {
            create("shell") {
                storeFile = rootProject.file(signing.getProperty("storeFile"))
                storePassword = signing.getProperty("storePassword")
                keyAlias = signing.getProperty("keyAlias")
                keyPassword = signing.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        getByName("debug") {
            signingConfigs.findByName("shell")?.let { signingConfig = it }
        }
        getByName("release") {
            isMinifyEnabled = false
            signingConfig = signingConfigs.findByName("shell")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}
