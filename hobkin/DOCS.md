# Hobkin

Talk to your home from the Hobkin app on your Android phone. This app runs on your Home Assistant and connects your phone to Google's Gemini, which listens and answers.

## Set up

1. Make a Gemini API key in [Google AI Studio](https://aistudio.google.com/apikey). Turn on billing for it. Google charges for use, and a free key allows only a few conversations a day. For apps used in the EEA, Switzerland and the UK, [Google's terms](https://ai.google.dev/gemini-api/terms) ask for a paid key. The daily limit on the Configuration tab caps your minutes.
2. Paste it into **Gemini API key** on the Configuration tab, save, and start Hobkin.
3. In **Settings > Voice assistants > Expose**, choose what Hobkin may see and control.
4. Open the Hobkin app on your phone, on the same Wi-Fi, and tap **Find my home**.
5. Type the 6-digit code that appears in your Home Assistant notifications.

### Without the app store (Home Assistant Container)

If your Home Assistant has no **Apps** (or **Add-ons**) in Settings, run Hobkin next to it with Docker Compose on a Linux machine:

1. Download this repository to the machine that runs Home Assistant.
2. In Home Assistant, as an administrator, open your profile, then **Security**, and create a long-lived access token. It has all the rights of your account, so keep it only on this machine.
3. Next to `compose.yaml` make a file named `.env` with `HA_TOKEN=` and `GEMINI_API_KEY=`, each followed by its value. Close it to others with `chmod 600 .env`.
4. Run `docker compose up -d`, then continue with step 3 above.

If Home Assistant runs on another machine or port, change `HA_URL` in `compose.yaml` first. The log is in `docker compose logs`. After a change of settings run `docker compose up -d` again.

## What he can do

He sees and controls only what you exposed to Assist. Commands go through Home Assistant's own Assist, so he can do what Assist can do.

Before a door, garage, gate or valve opens, a lock is unlocked or an alarm goes off duty, your phone shows a button. Nothing happens until you press it, whatever he heard or says. The same goes for a script or scene that could open something, or whose steps cannot be read. To put the button before something else too, give that device the label **Ask first** in Home Assistant. A switch with a harmless name that opens a door is not recognised, so give it the label. A cover without a type (**Show as** in its settings) counts as a garage door: set it to shutter or blind and the button goes away.

- **Take it back:** for five minutes the last change can be put back, by voice or with the button in the app.
- **Later:** "in ten minutes", "at ten". These orders are kept here and survive a restart. More than ten minutes late, they are no longer done.
- **Tonight is different:** he can let automations that only switch lights, music, a robot, heating, blinds or fans by the clock rest until the night is over. He switches them on again by himself. If Hobkin is removed meanwhile, switch them on yourself: a notification in Home Assistant lists them.
- **Timers and alarms** ring in your phone's own clock.
- **Without Gemini** (no key, or the daily limit is used up) plain orders still go to Assist.

## Away from home

You need a way to open your Home Assistant from outside over https: Home Assistant Cloud, or your own address set as the internet URL under **Settings > System > Network**.

1. Open **Settings > Marketplace**, choose **Add from link**, enter this repository's address, and install Hobkin. Home Assistant asks you to connect GitHub for this.
2. Keep the address it suggests. If the setup does not open by itself, go to **Settings > Devices & services**, choose **Add integration** and pick Hobkin.
   Before Home Assistant 2026.11 there is no Marketplace: add the repository in HACS as a custom repository of the type Integration, or copy `custom_components/hobkin` into your `config/custom_components` folder. Then restart and add the integration.
3. Open the Hobkin app once at home. Its Settings then say that Away from home is on.

The integration only lets in phones that are already paired, and passes on their conversation with Hobkin. New phones can be paired only at home. To switch it off, delete the integration.

## Privacy

- While you talk, your voice, your home's name, the states of exposed devices and remembered facts go to Google's Gemini under Google's terms.
- Talks from the phone are not recorded here. Talks through a speaker are kept as sound and text files in the share folder only if you set **Keep recordings** above 0.
- If you ask him to learn your voice, clips of it are kept in the share folder and compared here, not on the internet. To forget a voice, delete that person's folder in `share/hobkin/voices` and restart Hobkin. Ask people before he learns their voice.
- Facts you ask him to remember, jobs you tell him are done, orders for later, the time of each phone's last visit, minutes used today and a fingerprint of each phone's key are kept on your Home Assistant.
- At home the connection from your phone is not encrypted, but the phone's key is never sent over it after pairing. Do not open port 8765 to the internet: from outside use the Hobkin integration, which works over https only.

## If something is wrong

- **The app does not find your home:** type your Home Assistant's address in the app. The phone must be on the same network.
- **He cannot answer:** look at the Log tab (or `docker compose logs`). Usually the API key is missing or wrong, or the daily limit is used up.
- **Every conversation fails after turning on Web search:** your Gemini plan may not include it. Turn it off.
- **He does not find a device:** check that it is exposed, and try the same command in Assist.
- **No pairing code appears:** after 20 wrong codes pairing locks. Restart Hobkin and try again.
- **You lost a phone:** on another paired phone, open Settings in the Hobkin app, then Paired phones, and remove it. If it was your only one, pair a new phone first.

## A speaker in the room

Hobkin can also talk through a Home Assistant Voice PE with the [voicepe-realtime firmware](https://github.com/TristanBrotherton/voicepe-realtime-firmware). Set a **speaker password** here and give the speaker the same one (`va_token`), with the address `ws://<your Home Assistant>:8765/speaker` (`va_url`). If the speaker's software has no password, fill in the **speaker address** instead. Leave **Assistant name** empty for Hobkin's house-spirit persona, or set a name for a plain assistant. On the first start he downloads two models (about 500 MB): one tells voices apart, the other listens when Gemini hears nothing or cannot be reached.

```yaml
substitutions:
  name: home-assistant-voice-pe
  friendly_name: Home Assistant Voice PE
  api_key: !secret api_key
  ota_password: !secret ota_password
  wifi_ssid: "unused"
  wifi_password: "unused"
  va_url: "ws://<HA-IP>:8765/speaker"

packages:
  realtime: !include voicepe-realtime-firmware/home-assistant-voice.realtime.yaml

# Keep the Wi-Fi credentials already provisioned over Bluetooth
wifi:
  ssid: !remove
  password: !remove
```

**Timers:** when a timer is over the speaker says its name with Home Assistant's own voice (text-to-speech, for example Piper) and rings, louder than usual, in turns, until its button is pressed or it hears its wake word. The name is the text in `input_text.<timer>_label` if you have such a field, or else the timer's own name.

**Pause while talking:** name the television here, for example `media_player.tv`. It is paused at the wake word and goes on after the talk. Ask for it to stay paused and it does. If your television only tells Home Assistant that it is on, not what it plays, something you paused with the remote starts again too.

A speaker has no button. So doors, locks, garages and alarms do not open through it. Things that only carry your label "Ask first" need a clear spoken yes.
