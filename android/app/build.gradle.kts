plugins {
    id("com.android.application")
}

android {
    namespace = "apesketch.trial"
    compileSdk = 37

    defaultConfig {
        // Throwaway id for the A0 trial. The real one is chosen in A1 (spec, open question 2).
        applicationId = "dev.apesketch.trial"
        minSdk = 29
        targetSdk = 36
        versionCode = 1
        versionName = "a0"
    }

    buildTypes {
        // Latency is judged on the optimised build, installed with the debug key.
        release { signingConfig = signingConfigs.getByName("debug") }
    }
}

kotlin { jvmToolchain(21) }

dependencies {
    implementation(project(":ink"))
    implementation("androidx.graphics:graphics-core:1.0.4")
    implementation("androidx.input:input-motionprediction:1.0.1")
    implementation("androidx.ink:ink-authoring:1.0.0")
    implementation("androidx.ink:ink-brush:1.0.0")
    implementation("androidx.ink:ink-rendering:1.0.0")
    implementation("androidx.ink:ink-strokes:1.0.0")
}
