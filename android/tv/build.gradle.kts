plugins {
    id("com.android.application")
    id("kotlin-android")
}
android {
    namespace = "com.lumiaiq.swingtv"
    compileSdk = 36
    defaultConfig {
        applicationId = "com.lumiaiq.swingtv"
        minSdk = 24
        targetSdk = 36
        versionCode = 1
        versionName = "1.0"
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_11
        targetCompatibility = JavaVersion.VERSION_11
    }
    kotlinOptions { jvmTarget = "11" }
    buildTypes.getByName("release") {
        signingConfig = signingConfigs.getByName("debug")
    }
}
dependencies {
    implementation("androidx.media3:media3-exoplayer:1.9.2")
}
