# Hobkin for Home Assistant

![Hobkin](hobkin.png)

The home side of Hobkin: talk to your home in a live, natural voice from the [Hobkin Android app](https://play.google.com/store/apps/details?id=si.retar.hobkin) or a [Home Assistant Voice PE speaker](hobkin/DOCS.md#a-speaker-in-the-room).

To install it, open **Settings > Apps > App store** in Home Assistant, add this repository's address under **Repositories**, and install Hobkin. (Before Home Assistant 2026.2, apps were called add-ons.) Then follow [the guide](hobkin/DOCS.md). Home Assistant Container has no app store: use `compose.yaml` as [the guide](hobkin/DOCS.md#without-the-app-store-home-assistant-container) says.

The optional integration in `custom_components/hobkin` lets paired phones talk to it away from home; [the guide](hobkin/DOCS.md#away-from-home) says how.

**Early version.** So far it has run in one home. Get the Android app on [Google Play](https://play.google.com/store/apps/details?id=si.retar.hobkin). Its [privacy policy](PRIVACY.md).

You need your own Gemini API key, and Google charges for its use.

Not affiliated with Home Assistant or Google.

Test: `uv run --no-project --with-requirements hobkin/requirements.txt python test_hobkin.py`
