#!/usr/bin/env bash
# Build FlipDesk for Android without Gradle or Google's SDK downloads:
#   native/dist/FlipDesk-Android-<VERSION>.apk   sideload / GitHub release
#   native/dist/FlipDesk-Android-<VERSION>.aab   Google Play upload (signed with the upload key)
# Same result as `./gradlew assembleRelease bundleRelease` (CI uses Gradle; this is for machines
# that can't reach Google's servers).
#
# Needs:
#   sudo apt-get install android-framework-res zipalign apksigner dalvik-exchange openjdk-17-jdk-headless
#   BUNDLETOOL=/path/to/bundletool-all-1.18.1.jar   (github.com/google/bundletool releases; aapt2 is taken from inside it)
#   ANDROID_JAR=/path/to/android-36.jar   (compile-time API stubs, e.g. Reginer/aosp-android-jar android-36/android.jar)
#   KOTLINC=/path/to/kotlinc/bin/kotlinc  (Kotlin 1.9.x compiler from the JetBrains GitHub releases: its stdlib has no
#                                         invokedynamic lambdas, which Android can't run without the Gradle desugaring step)
#   KEYSTORE=flipdesk-release.jks KS_PASS=... KEY_ALIAS=flipdesk [KEY_PASS=...]
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
VERSION=${VERSION:-$(tr -d '[:space:]' < "$REPO/VERSION")}
IFS=. read -r MAJ MIN PAT <<< "$VERSION"
CODE=$((MAJ * 10000 + MIN * 100 + PAT))
PKG=com.smlresale.flipdesk
MIN_SDK=26; TARGET_SDK=36
FRAMEWORK_RES=${FRAMEWORK_RES:-/usr/share/android-framework-res/framework-res.apk}
: "${BUNDLETOOL:?set BUNDLETOOL to bundletool-all-*.jar}"
: "${ANDROID_JAR:?set ANDROID_JAR to an android-36 android.jar}"
: "${KOTLINC:?set KOTLINC to the kotlinc binary}"
: "${KEYSTORE:?set KEYSTORE (and KS_PASS, KEY_ALIAS)}"
KEY_ALIAS=${KEY_ALIAS:-flipdesk}; KEY_PASS=${KEY_PASS:-${KS_PASS:?}}
KSTDLIB=$(cd "$(dirname "$KOTLINC")/../lib" && pwd)/kotlin-stdlib.jar
OUT=$REPO/native/dist
W=$(mktemp -d)
trap 'rm -rf "$W"' EXIT
mkdir -p "$W"/{gen,classes,assets/www,lib,tools} "$OUT"
unzip -q -o "$BUNDLETOOL" linux/aapt2 -d "$W/tools" && AAPT2="$W/tools/linux/aapt2" && chmod +x "$AAPT2"
BT() { java -jar "$BUNDLETOOL" "$@" 2>&1 | grep -v "JAVA_TOOL_OPTIONS\|_JAVA_OPTIONS" || true; }

echo "==> manifest ($VERSION / $CODE, target SDK $TARGET_SDK)"
sed -e "s#<manifest xmlns:android=\"http://schemas.android.com/apk/res/android\">#<manifest xmlns:android=\"http://schemas.android.com/apk/res/android\" package=\"$PKG\" android:compileSdkVersion=\"$TARGET_SDK\" android:compileSdkVersionCodename=\"16\" android:versionCode=\"$CODE\" android:versionName=\"$VERSION\">\n    <uses-sdk android:minSdkVersion=\"$MIN_SDK\" android:targetSdkVersion=\"$TARGET_SDK\" />#" \
    -e "s#\${applicationId}#$PKG#g" "$HERE/app/src/main/AndroidManifest.xml" > "$W/AndroidManifest.xml"

echo "==> web app → assets/www"
(cd "$REPO/native/shared-app" && find . -type f ! -name '*.go' -exec cp --parents {} "$W/assets/www/" \;)

echo "==> resources (aapt2)"
"$AAPT2" compile --dir "$HERE/app/src/main/res" -o "$W/res.zip"
LINK=(-I "$FRAMEWORK_RES" --manifest "$W/AndroidManifest.xml" --min-sdk-version $MIN_SDK --target-sdk-version $TARGET_SDK
      --compile-sdk-version-code $TARGET_SDK --compile-sdk-version-name 16
      --version-code $CODE --version-name "$VERSION" "$W/res.zip")
"$AAPT2" link "${LINK[@]}" -A "$W/assets" --java "$W/gen" --emit-ids "$W/ids.txt" -o "$W/app.ap_"
"$AAPT2" link "${LINK[@]}" --proto-format --stable-ids "$W/ids.txt" -o "$W/proto.zip"   # same resource IDs, bundle format

echo "==> compile"
javac -nowarn -source 8 -target 8 -cp "$ANDROID_JAR" -d "$W/classes" $(find "$W/gen" -name '*.java') 2>&1 | grep -v "bootstrap classpath\|^warning: \[options\]\|^1 warning" || true
"$KOTLINC" -nowarn -jvm-target 1.8 -Xlambdas=class -Xsam-conversions=class -Xno-param-assertions -Xno-call-assertions \
    -cp "$ANDROID_JAR:$W/classes" -d "$W/classes" $(find "$HERE/app/src/main/java" -name '*.kt') 2>&1 | grep -v "^warning:" || true
test -f "$W/classes/com/smlresale/flipdesk/MainActivity.class"

echo "==> dex"
# the stdlib's Java 9 module-info confuses dx; Android never reads it
cp "$KSTDLIB" "$W/lib/kotlin-stdlib.jar" && zip -q -d "$W/lib/kotlin-stdlib.jar" 'META-INF/versions/*' 'module-info.class' >/dev/null 2>&1 || true
dalvik-exchange --dex --min-sdk-version=$MIN_SDK --output="$W/classes.dex" "$W/classes" "$W/lib/kotlin-stdlib.jar"

echo "==> APK"
cp "$W/app.ap_" "$W/unsigned.apk"
(cd "$W" && zip -q unsigned.apk classes.dex)
zipalign -f -p 4 "$W/unsigned.apk" "$W/aligned.apk"
APK=$OUT/FlipDesk-Android-$VERSION.apk
apksigner sign --ks "$KEYSTORE" --ks-pass "pass:$KS_PASS" --ks-key-alias "$KEY_ALIAS" --key-pass "pass:$KEY_PASS" \
    --min-sdk-version $MIN_SDK --v4-signing-enabled false --out "$APK" "$W/aligned.apk"
apksigner verify --min-sdk-version $MIN_SDK "$APK"

echo "==> app bundle"
M="$W/module"; mkdir -p "$M/manifest" "$M/dex"
(cd "$M" && unzip -q "$W/proto.zip" && mv AndroidManifest.xml manifest/)
cp "$W/classes.dex" "$M/dex/"
cp -r "$W/assets" "$M/assets"
(cd "$M" && zip -q -r -X "$W/base.zip" .)
AAB=$OUT/FlipDesk-Android-$VERSION.aab
rm -f "$AAB"
BT build-bundle --modules="$W/base.zip" --output="$AAB"
# Google Play: the bundle is signed with your *upload* key (Play re-signs the APKs it delivers)
jarsigner -keystore "$KEYSTORE" -storepass "$KS_PASS" -keypass "$KEY_PASS" -sigalg SHA256withRSA -digestalg SHA-256 \
    "$AAB" "$KEY_ALIAS" 2>&1 | grep -v "JAVA_TOOL_OPTIONS\|_JAVA_OPTIONS" || true
jarsigner -verify "$AAB" 2>&1 | grep -q "jar verified" || { echo "bundle signature check failed"; exit 1; }
BT validate --bundle="$AAB"
echo "built $APK"
echo "built $AAB"
