// The brush model: plain Kotlin, no Android, so its tests run on the JVM.
plugins {
    id("org.jetbrains.kotlin.jvm")
}

kotlin { jvmToolchain(21) }

dependencies {
    testImplementation("junit:junit:4.13.2")
    testImplementation("com.google.code.gson:gson:2.11.0")
}

val fixtures = rootDir.resolve("../tests/fixtures")

tasks.test {
    inputs.file(fixtures.resolve("brush_cases.json"))
    systemProperty("fixtures", fixtures.path)
}
