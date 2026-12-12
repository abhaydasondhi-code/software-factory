# Shared settings for the scripts. Override any of them in your shell.
export ANDROID_HOME="${ANDROID_HOME:-$HOME/Library/Android/sdk}"
export PATH="$ANDROID_HOME/platform-tools:$ANDROID_HOME/emulator:$PATH"
APP_ID="com.factory.app"                    # Android applicationId and iOS bundle id
IOS_DERIVED="build/ios"
IOS_APP="$IOS_DERIVED/Build/Products/Debug-iphonesimulator/App.app"
