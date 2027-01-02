# Kuraboshi Soirée

A TV operating system from Kuraboshi. It starts straight into a dark, art-focused home
screen, with an app store, Steam, kids' profiles and your phone as a remote.
It is built on Fedora 45 and updates itself.

**Status: first version.** The home screen, app store, phone remote, parental
controls and refresh rate matching have been tested in the real window manager.
It has been installed and updated on one real PC, an HP desktop with an AMD Ryzen 7,
and an 8BitDo Ultimate 2 controller works. 4K at 120 Hz, HDR and Steam games have not
been checked on real hardware yet. Install it on a drive you don't mind erasing.

## Make the USB installer

You need a free GitHub account. GitHub does the building.

1. On github.com, make a new **public** repository named `kuraboshi-soiree`.
2. Upload everything in this folder to it, including the hidden `.github` folder.
   GitHub Desktop is the easiest way, because the website can skip hidden folders.
3. Open the **Actions** tab, choose **Build Kuraboshi Soirée**, then **Run workflow**.
   For an NVIDIA graphics card, also tick the NVIDIA box.
4. When it has a green check, open the run and download the installer at the bottom.
   It is a zip with an `.iso` file inside.
5. On your GitHub profile, open **Packages**, then `nexa-soiree` (it keeps this older name for now), then
   **Package settings**, and set it to **Public**. The TV gets its updates from there.
6. Write the `.iso` to a USB drive of 16 GB or more with Fedora Media Writer or
   balenaEtcher. This erases the USB drive.

## Install it

**Installing erases the drive you pick.** Unplug every drive that holds files you
want to keep before you start.

1. Open the PC's BIOS (usually Delete or F2 at startup). Set it to **UEFI**, with CSM or
   Legacy Boot off. On Gigabyte boards that is Boot, then CSM Support, then Disabled.
   For the NVIDIA version, turn Secure Boot off as well.
2. In the boot menu (F12 on Gigabyte, F9 on HP), pick the USB entry that starts with **UEFI**, then
   choose **Install Soiree**.
3. Pick the drive and your time zone. Make an administrator account too. The TV never
   asks for it, but it lets you fix things from a keyboard (Ctrl+Alt+F3).
4. Restart, remove the USB drive, and follow the welcome screen.

## 4K at 120 Hz

- **HDMI on the PC:** use it if the PC has one. It is the most reliable.
- **DisplayPort on the PC** (such as the Gigabyte B850 AORUS Elite WIFI7): an active
  DisplayPort 1.4 to HDMI 2.1 adapter into the TV can work, but on one test PC the TV
  lost the picture at every start until the cable was replugged. A plain HDMI cable
  fixed it.
- **HDMI on an AMD PC**: needs Linux 7.4 or newer to work without extra settings.
  Kuraboshi Soirée gets it when Fedora ships it.
- On the TV, switch on the HDMI port's high-bandwidth mode. Samsung calls it
  Input Signal Plus.

## HDR

Settings, Picture, HDR. **In apps that use it** is the best choice. The screen restarts
once, shows HDR for 15 seconds and asks if it looks right. No answer turns it off again.

- YouTube, Moonlight and Steam use it. Steam games also need Proton-GE as their
  compatibility tool, and HDR switched on in the game.
- Netflix, Disney+ and other streaming websites don't send HDR to Linux.
- The TV and the adapter both have to support HDR.

## Developer mode

Settings, Developer mode, On. A **System details** page appears below it, with live
readings and every detail of the PC, TV, storage, network and software.

## Controls

| | Gamepad | TV remote | Phone |
|---|---|---|---|
| Move, choose | D-pad, A | Arrows, OK | Arrows, OK |
| Back | B | Back | Back |
| Home | Guide (hold it in games) | Hold Back, or press it three times | Home |
| App options | Y or Start, or Down on a logo | Down on a logo | Options |
| Pointer | Left stick | | Trackpad |

A TV remote works through HDMI-CEC. Switch it on in the TV (Samsung: Anynet+). The PC
also needs an adapter that carries it, such as a Pulse-Eight USB-CEC adapter.

## Good to know

- Netflix plays up to 1080p on Linux. Disney+ and Prime Video are limited to about
  480p. Those limits are set by the services.
- YouTube uses VacuumTube, an unofficial app that shows YouTube's own TV interface.
  Its ad blocker is off to begin with. You can change that in its settings.
- For a screen that isn't TV-shaped, such as a 16:10 monitor, pick its shape in
  **Settings > Picture > Picture shape**. Only shapes the screen itself offers are
  listed. On a 16:9 TV a 16:10 picture is stretched or gets black bars; the TV
  decides which.
- If an app closes before its window appears, turn on Developer mode and open
  **Settings > System details > App in use**. It shows what the app said last.
- Crunchyroll has no TV version a PC may open, so its website runs in TV mode:
  enlarged to read from the couch, with a clear outline on the item the remote is
  on, and an episode opens full screen. Back leaves full screen. Not yet tried on
  a real TV.
- Kids' profiles control which apps open, for how long, and bedtime. They can't filter
  shows inside an app, so set up a kids' profile in Netflix and Crunchyroll too.
- The phone remote is not encrypted. Use it on a home network you trust.

## Change things

| What | Where |
|---|---|
| Name | `system_files/usr/lib/nokaze/nokaze_tv/product.json` |
| Apps in the store | `system_files/usr/lib/nokaze/nokaze_tv/apps.json` |
| Look of the home screen | `system_files/usr/lib/nokaze/nokaze_tv/web/tv/` |
| Logo and boot screen | `branding/`, `system_files/usr/share/plymouth/themes/nokaze/` |
| Programs included | `build_files/build.sh` |

Upload a change and GitHub builds a new version. The TV downloads it overnight and
uses it after the next restart. If a new version fails to start three times, the TV
goes back to the one before by itself.

Run the tests with `python3 -m pytest tests`.

## Yuki (optional)

Yuki is your own assistant. She runs on your server at home, not on the TV. Soirée
can open her page from a **Yuki** button at the top of the home screen.

- **Off until you set her up:** in **Settings > Yuki**, enter her address and compare the
  safety code with the one her installer printed. Nothing about her is in Soirée before that.
- **Never on a kids' profile:** the button isn't shown there, and asking for her is refused.
- **Her certificate:** her server signs its own. Soirée remembers the key that signs for
  her and lets the browser accept that one key only, in a browser profile used for
  nothing else.
- **Talking to her** needs a microphone on the box. Without one you can still type.
- Switch her off, change her address or forget her on the same page.

Tried with a stand-in for her server, not with the real one.

## Surround sound from separate speakers (optional)

Several speakers can play together as one surround set: the TV, a soundbar or a stereo pair
in front, Bluetooth speakers behind you, and so on. It is off until you set it up in
**Settings > Surround sound**, one screen with three steps and the room drawn beside them.

**1. Speakers.** A picture of the room from above. Go to a place, press OK and choose the
speaker that stands there. It plays a sound so you can check, and left and right set how loud
that speaker is.
- The front needs both sides: a TV or soundbar in the middle, a stereo pair, or one speaker on
  each side.
- A stereo pair (two speakers that connect as one, such as powered bookshelf speakers): choose
  it at Front left or Front right and answer "A stereo pair". It takes both places. If its two
  speakers stand the other way round, "Swap left and right" on that place fixes it.
- A subwoofer plugged into another speaker: under Subwoofer choose "Plugged into" that speaker.
- Bluetooth speakers are paired on the same screens. A speaker that has a place is called again
  by itself whenever it is missing, so switching it on is enough to bring it back.

**2. Microphone.** Any USB microphone or webcam. Best where you sit. It can also stay by the TV:
say how far away you sit and the timing is worked out for your seat.

**3. Measure.** One run sets three things. First the room is listened to by itself. Then each
speaker plays a few soft rising notes and one gliding tone, about 15 seconds for each. Point
the microphone at the ceiling, so no speaker is favoured.
- Timing: Bluetooth speakers all play late, each by its own amount. Every speaker is made to
  wait for the slowest one. Then it checks its own work: every speaker plays its notes once
  more with its delay in place, what is still off by more than 3 ms is put right, and that is
  checked once more. The screen says what the last check found.
- A speaker whose short notes come out unclear (some soundbars reshape them, or open slowly
  after silence) is timed from the long tone instead. If a speaker is not heard, the screen
  says whether the microphone heard nothing at all or heard it without being able to time it.
- Loudness: every speaker is set equally loud at your seat.
- Room correction, for your seat: low notes that boom there are turned down; a single pitch
  that rings out over its neighbours, which is what makes voices muddy or harsh, is turned
  down on the front speaker; and the other speakers are brought towards the sound of the
  front one. At most six gentle filters each. No bass is asked of a speaker that has none,
  nothing is lifted by more than 4 dB, and a hole in the sound is not filled. A broad slope is
  left alone, because that may just as well be the microphone's own colour.
- Loudness and room correction are only set with the microphone at your seat: bass and tone
  are different in every spot of a room. With the microphone by the TV only the timing is set.
- Noise: the room's steady noise (a fan, the fridge) is told apart from noise that comes and
  goes (someone talking across the room, a door). If someone is talking while the room is
  listened to, it waits for a calmer moment. A tone that someone talked over is thrown away
  and played again, up to three times; if it never gets a clean one, that speaker's loudness
  and room correction stay as they were and the screen says so. A pitch at which the speaker
  can't be heard above the room's own noise is left alone.

**Sound character** is how the whole set sounds, to taste: Natural, Warm, Crisp, Cinema, Clear
voices, Late night, or "Your own" with bass, voices and treble set by hand (6 dB up or down at
most). Every profile keeps its own, children's profiles too, and it changes the moment someone
else signs in. "Play some music" plays a short piece to hear it with. It is set while the
speakers go on playing, with no gap in the sound. It is part of surround sound: with surround
off, sound goes to the TV as it is. Room correction is separate and the same for everybody.

A soundbar with a surround mode of its own (virtual surround, Dolby Pro Logic II and the like)
makes up rear sound from stereo by itself. With real speakers behind you in the set, switch
the soundbar to its stereo mode before measuring, so the two don't both do it. Set its own
bass and voice buttons the way you like them first, and leave them there afterwards.

**Fine-tune** holds everything that can be set by hand: timing by ear, each speaker's loudness,
room correction on or off, what the other speakers play for stereo sound ("Surround effect",
"Same on every speaker", "Front only"), how far sound is behind the picture, and:

- **Chime when a speaker comes back:** a Bluetooth speaker plays late by a new amount every
  time it connects, also after the box starts. Once it has been back for six seconds, it and
  one speaker that stayed play a chime of two and a half seconds at the same moment: notes
  that glide up on the one, down on the other, so the microphone tells them apart even while
  a show plays. The one that came back is then set right against the other. It needs the
  microphone of the last measurement left plugged in, and does nothing without it. If the
  chime is not heard clearly twice, the speaker is left as it was and the row says so. On by
  default after the first measurement; wired speakers never chime.

- **Keep in time while playing (a trial):** with the microphone left plugged in, Soirée
  listens to the room while a show or music plays, about 12 seconds every half minute, and
  works out from that sound alone whether the rear left and rear right speakers are still in
  time with the front. It plays no test sound. When two looks agree that a speaker has
  drifted by 8 ms or more it is moved, and the next look checks that it turned up where it
  belongs; if not, the move is taken back. It needs stereo sound, "Surround effect" and one
  front speaker or stereo pair, and it can't tell anything from a single voice in the middle.
  "What it heard" lists the last looks, for seeing why it did or did not act. What the
  microphone hears is worked on inside the box and not kept.

If a front speaker is switched off, sound goes back to the TV until it returns. If a rear one
is off, the rest carry on.

Nothing of this interrupts the sound: a speaker's delay, the fill, room correction and sound
character are changed while it plays, and read back to see that they took.

How it works: `nokaze_tv/surround.py` (routing, timing), `tone.py` (loudness, room correction,
noise) and `live.py` (keeping in time from what plays). `ci/sound-check.sh` tries all of it
against a real sound system with stand-in speakers of different lateness, loudness and sound, a
stand-in microphone and a stand-in room; the "Check surround sound" workflow runs that on
Fedora 45 and Debian 13.

**What has not been tried: anything real.** No real Bluetooth speaker, microphone or room. The
stand-in room has no echoes; echoes and noise were only tried in arithmetic on made-up rooms.
Whether each app really holds its picture back is unknown. Telling players how late the sound
is works on the PC build's sound system (PipeWire 1.6) and not on the Raspberry Pi build's
older one (1.4). One Bluetooth radio carries two or three speakers well, not more. Keeping in
time while playing is not dependable on real speakers: in made-up rooms where nothing wobbles
it ended right in 8 to 9 of 10, but once every speaker and the microphone wobble in time by a
millisecond, as real wireless speakers and USB microphones do, it can tell almost nothing
(1 room of 24). It needs a different way of telling the speakers apart, which is not built
yet. It only works with "Surround effect", not with "Same on every speaker".

## Raspberry Pi 5

There is a second build for a Raspberry Pi 5. It is Raspberry Pi OS Lite with the same
Soirée on top, because that is where the Pi's sound, video chip and pins work today.

**Status: built, never started on a real Pi.** GitHub builds the image on an ARM computer
and opens Soirée's home screen in the image's own software before keeping it. That proves
the software runs on ARM. It proves nothing about the Pi's own hardware: picture, sound,
Wi-Fi, the remote and start-up are all untried.

- **Make it:** on GitHub, open **Actions > Build the Raspberry Pi image > Run workflow** and
  tick **Save the image**. Download `soiree-pi5` from the finished run and unzip it.
- **Flash it:** in Raspberry Pi Imager choose **Use custom** and pick `soiree-pi5.img.xz`.
  Filling in Imager's own settings (a user name, Wi-Fi, SSH) should give you a way to log
  in for repairs. That is untried too.
- **What is different from the PC build:**
  - No updates yet. A new version means flashing again.
  - Steam, Plex HTPC, Spotify and PCSX2 are not in the store: they have no ARM version.
  - The web player is Chrome for ARM and comes with the image.
  - Wi-Fi starts set to the United States (`WIFI_COUNTRY` in `pi/setup.sh`).
- **Where things are:** `pi/build-image.sh` builds it, `pi/setup.sh` runs inside the image,
  `pi/test-home.sh` is the home-screen check, and `pi/files/` holds what differs on a Pi.

## Updates

- **Versions** are numbered, such as 1.0.55. The first two numbers are in the `VERSION`
  file; change them when you want a new 1.1 or 2.0. The last number is the build and
  goes up by itself. **Settings > Updates and time zone** shows the installed version,
  the one waiting, and the one you can go back to. Every released version also stays
  in the registry under its number, such as `ghcr.io/pgngamer/nexa-soiree:1.0.55`.
- **On GitHub:** a new version is built every night if Fedora or this project changed. It
  is started in a virtual PC, and only released if its home screen opens.
- **On the TV:** the PC looks for a released version at about 4 in the morning and
  downloads it. It restarts to finish between 3 and 6, if nobody has touched it for half
  an hour, nothing is playing, no game is open and no app is installing.
- **If you use Sleep:** choosing Sleep with an update waiting restarts first, then sleeps.
- **If a new version doesn't open the home screen:** the PC tries three times, goes back to
  the version that worked, and skips the broken one.
- To only update when you restart, open **Settings > Updates and time zone** and change
  **Install updates**.
