// The vHub shell: the kitchen screen's whole app. A full-screen WebView on
// the hub, set as the home screen. All UI is the server's, so the hub
// changes by deploying vHub, not by reinstalling this.
plugins {
    id("com.android.application")
}

android {
    namespace = "com.crowdersoup.vhub"
    compileSdk = 37

    defaultConfig {
        applicationId = "com.crowdersoup.vhub"
        minSdk = 26
        targetSdk = 36
        versionCode = 2
        versionName = "0.2"
        buildConfigField("String", "HUB_URL", "\"https://hub.crowdersoup.com/hub/\"")
    }

    buildFeatures {
        buildConfig = true
    }

    signingConfigs {
        // A fixed key in the repo, so a rebuilt shell installs over the old
        // one. It's only ever sideloaded onto our own screens.
        create("shell") {
            storeFile = file("shell.keystore")
            storePassword = "vhub-shell"
            keyAlias = "shell"
            keyPassword = "vhub-shell"
        }
    }

    buildTypes {
        getByName("debug") { signingConfig = signingConfigs.getByName("shell") }
        getByName("release") {
            isMinifyEnabled = false
            signingConfig = signingConfigs.getByName("shell")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}
