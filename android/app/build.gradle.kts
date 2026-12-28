plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "cloud.nergaa.modem"
    compileSdk = 36

    defaultConfig {
        applicationId = "cloud.nergaa.modem"
        minSdk = 24
        targetSdk = 36
        // CI stamps every build so a newer APK installs over the older one.
        versionCode = (System.getenv("VERSION_CODE") ?: "1").toInt()
        versionName = System.getenv("VERSION_NAME") ?: "0.1.0"
    }

    // The key made by make-signing-key.sh. Never commit it: whoever has it can publish updates to the app.
    // Without it the release build is unsigned, which is enough to check that it compiles.
    val keystore = System.getenv("MODEM_KEYSTORE").orEmpty()
    signingConfigs {
        if (keystore.isNotEmpty()) create("release") {
            storeFile = file(keystore)
            storeType = "PKCS12"
            storePassword = System.getenv("MODEM_KEYSTORE_PASSWORD")
            keyAlias = "modem"
            keyPassword = System.getenv("MODEM_KEYSTORE_PASSWORD")
        }
    }

    buildTypes {
        release {
            signingConfig = signingConfigs.findByName("release")
            isMinifyEnabled = false
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.work:work-runtime-ktx:2.9.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("com.google.android.material:material:1.12.0")
    implementation("androidx.recyclerview:recyclerview:1.3.2")
    implementation("androidx.swiperefreshlayout:swiperefreshlayout:1.1.0")
}
