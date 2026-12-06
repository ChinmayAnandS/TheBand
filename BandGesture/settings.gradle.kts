pluginManagement { repositories { google(); mavenCentral(); gradlePluginPortal() } }
dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
        maven("https://getsensr-io.github.io/mobile_sensorbio_sdk_android_binary/") {
            content { includeGroup("com.sensorbio") }
        }
    }
}
rootProject.name = "BandGesture"
include(":app")
