# Folder Agent factory image. Every base is pinned by digest, so the same bytes
# run the tests and build the APK on every run. Nothing is downloaded here: the
# JDK, Gradle and Node come from their own pinned images. The Android SDK is not
# baked in; the factory mounts the runner's installed SDK read-only at
# /opt/android-sdk (see factory.json), so this image accepts no licence itself.
# Versions match the phone build: JDK 21, Gradle 8.11.1, AGP 8.9.2, SDK 35.
FROM eclipse-temurin@sha256:43151467884a80872f6b3683c08969a8d07188ce3d0c357da52bb7e931c350c1 AS jdk
FROM gradle@sha256:7990a44ed0ad609ee740426d3becc69ae7d10a5ed14da7e354ad83cf7ef1d087 AS gradle
FROM node@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070 AS node
FROM python@sha256:d1f53c761efb83cc3c238a8ee02e85384c7482f2b282fcbc817e5a38e3d55cd7
COPY --from=jdk /opt/java/openjdk /opt/java/openjdk
COPY --from=gradle /opt/gradle /opt/gradle
COPY --from=node /usr/local/bin/node /usr/local/bin/node
ENV JAVA_HOME=/opt/java/openjdk \
    GRADLE_HOME=/opt/gradle \
    PATH=/opt/java/openjdk/bin:/opt/gradle/bin:/usr/local/bin:/usr/bin:/bin \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN python3 -c "import sys; assert sys.version_info[:2] == (3, 12)" \
 && java -version && javac -version && node --version && git --version \
 && gradle --version --no-daemon -q >/dev/null
