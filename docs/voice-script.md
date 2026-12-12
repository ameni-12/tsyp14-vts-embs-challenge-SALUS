# SALUS voice script and intent list

Companion to [voice-agent-plan.md](voice-agent-plan.md). Written 12 December 2026. Draft: nothing here is recorded or built yet.

- **Part A** is everything SALUS says: 58 lines to record, per language.
- **Part B** is everything people say to SALUS: the closed word list for safety states and 17 intents for normal driving, with example sentences to start a classifier from.

How to read the Tunisian column:

- It is written in Latin letters with the usual digits (3 = ع, 7 = ح, 9 = ق). The Arabic-script spelling is added by the person who records, since the app shows whichever script the user picked in settings.
- **Every Tunisian line is a draft by a non-native writer.** The person who records it should change any wording that sounds wrong; the recording is what counts.
- French words are kept where Tunisian speakers normally use them (capteur, écran, bouton, appel).
- The first-aid cards (L20 to L34) have **no Tunisian draft on purpose**. A wrong word in a compression instruction could do harm, so those are written with the medical reviewer, not guessed here.

## Part A. What SALUS says

`{digit}` is one of 2 to 9. `{n}` is 1 to 10. Lines marked *fixed* are copied word for word from the existing cards in `src/cabinguard/hmi/static/app.js` and must not be reworded without the reviewer.

### A1. Start and status (9 lines)

| ID | When | English | Tunisian (draft) |
|---|---|---|---|
| L01 | Driving mode starts, all good | SALUS is on. Sensors OK. | SALUS yekhdem. Les capteurs labes. |
| L02 | Starts on a phone that cannot listen | SALUS is on, voice-out only. | SALUS yekhdem, yahki barka, ma yesma3ch. |
| L03 | First run, consent | While you drive, this phone listens for the word SALUS. Everything is processed on this phone. Nothing is recorded or sent. | Wa9t tsou9, el telifoun yestanna kelmet SALUS. Kol chay yet3adda fi telifounek. Ma yetsajjel chay w ma yetb3ath chay. |
| L04 | Pulse sensor lost | Pulse sensor lost. | Capteur el 9alb ma3adech yekhdem. |
| L05 | Camera lost | Camera lost. | El caméra ma3adech tekhdem. |
| L06 | Any other sensor lost | A sensor is lost. Monitoring is limited. | Famma capteur ma3adech yekhdem. El mora9ba na9sa. |
| L07 | Sensors recovered | Sensors back. | Les capteurs rj3ou. |
| L08 | Phone lost the laptop | Link to the car lost. | El connexion m3a el karhba t9at3et. |
| L09 | Link recovered | Link restored. | El connexion rj3et. |

### A2. The challenge (4 lines, 8 digit versions of the first two)

Hard limit: L10 lasts at most 1.0 s and L11 at most 0.5 s in every language. Record each digit as a whole sentence, not spliced.

| ID | When | English | Tunisian (draft) |
|---|---|---|---|
| L10 | ALERT | Are you OK? Say {digit}. | Labes? 9oul {digit}. |
| L11 | VERIFICATION | {digit}. Now. | {digit}. Tawa. |
| L12 | Answer accepted | OK. Monitoring. | Behi. Nkammel nra9eb. |
| L13 | Voice not accepted this time | Tap or steer. | Enzel 3al écran wala 7arrek el volant. |

Digits: two / thnin, three / tletha, four / arb3a, five / khamsa, six / setta, seven / sab3a, eight / thmanya, nine / tes3a.

### A3. The stop and the call (7 lines)

| ID | When | English | Tunisian (draft) |
|---|---|---|---|
| L14 | Stop requested or braking | The car is stopping by itself. Driver, if you are fine, press the console button. | El karhba bech ta9ef wa7adha. Ya chauffeur, ken enti labes, enzel 3al bouton mta3 el console. |
| L15 | Cancelled from the console | Stop cancelled from the console. | El wa9fa tlaghat mel console. |
| L16 | Stopped | The car has stopped. Calling 190 in five seconds. Say no or tap to cancel the call. | El karhba wa9fet. Bech nkallem 190 ba3d khamsa secondes. 9oul le wala enzel bech tlaghi el appel. |
| L17 | Call cancelled | Call cancelled. | El appel tlagha. |
| L18 | Android opened the dialler | Tap the green button to call 190. | Enzel 3al bouton lakhdher bech tkallem 190. |
| L19 | Nobody has engaged, loop | Emergency. The driver needs help. Tap the screen or say yes. | Urgence. El chauffeur yest7a9 3awn. Enzel 3al écran wala 9oul ey. |
| L58 | Emergency contact answered: played three times on the loudspeaker, for the person called | This is an automatic call from SALUS. The driver of this phone may need help. The car has stopped. Please stay on the line. | Hedha appel automatique men SALUS. Moula el telifoun hedha yest7a9 3awn. El karhba wa9fet. O93od 3al khatt. |

L58 names no medical class and no location. In demo builds L16 and L51 say "your emergency contact" in place of "190"; record both versions.

### A4. First-aid cards (15 lines, fixed, not reviewed by a clinician)

| ID | Card | English (fixed) |
|---|---|---|
| L20 | Cardiac, title | Possible heart problem. |
| L21 | Cardiac 1 | Call 190 now. Put the phone on speaker. |
| L22 | Cardiac 2 | If they are not breathing normally, lay them on their back on a firm surface. |
| L23 | Cardiac 3 | Push hard and fast in the centre of the chest: 5 to 6 cm deep, 100 to 120 a minute. |
| L24 | Cardiac 4 | Do not stop until help arrives or they start breathing normally. |
| L25 | Seizure, title | Possible seizure. |
| L26 | Seizure 1 | Protect the head: put something soft under it. Loosen tight clothing at the neck. |
| L27 | Seizure 2 | Do not hold them down. Do not put anything in their mouth. |
| L28 | Seizure 3 | When the jerking stops, check breathing. If breathing, put them in the recovery position. |
| L29 | Seizure 4 | Call 190. Note how long the seizure lasted. |
| L30 | Uncertain, title | Driver unwell. |
| L31 | Uncertain 1 | Call 190 now. Put the phone on speaker. |
| L32 | Uncertain 2 | Check breathing: look, listen and feel for up to 10 seconds. |
| L33 | Uncertain 3 | Not breathing normally: push hard and fast in the centre of the chest, 100 to 120 a minute. |
| L34 | Uncertain 4 | Breathing: put them in the recovery position and keep checking until help arrives. |

When a call to 190 is already active, the "Call 190" steps (L21, L29, L31) are skipped, not reworded.

### A5. Coach helpers (6 lines, 10 versions of the timer)

| ID | When | English | Tunisian (draft) |
|---|---|---|---|
| L35 | Uncertain card, to pick step 3 or 4 (**new question, needs the reviewer**) | Are they breathing normally? Say yes or no. | Yetnaffes normal? 9oul ey wala le. |
| L36 | Compression beat starts | Follow the beat. | Tabba3 el rythme. |
| L37 | Seizure timer, every minute | One minute. / {n} minutes. | D9i9a. / {n} d9aye9. |
| L38 | Word not understood in the coach | I did not understand. Say next, repeat or back. | Ma fhemtech. 9oul ba3d, 3awed, wala arja3. |
| L39 | End of a card | Say repeat to hear the steps again. | 9oul 3awed bech tesma3 el marahel mara okhra. |
| L40 | "Stop talking" in the coach | I have stopped talking. Tap the screen to start again. | Sket. Enzel 3al écran bech nebda men jdid. |

### A6. Answers in normal driving (17 lines)

| ID | Answers intent | English | Tunisian (draft) |
|---|---|---|---|
| L41 | (wake word heard) | Yes? | Ey, tfadhel. |
| L42 | `status`, `sensors` | All sensors are working. | Les capteurs el kol yekhdmou. |
| L43 | `what_if_no_answer` | If you do not answer, the car slows down and stops by itself, and help is called. | Ken ma tjewebch, el karhba tna99es w ta9ef wa7adha, w yetkallem el is3af. |
| L44 | `how_cancel` | To cancel a stop, press the button on the console. | Bech tlaghi el wa9fa, enzel 3al bouton mta3 el console. |
| L45 | `mute` | Muted. Alerts stay on. | Sakket el sout. Les alertes yo93dou yekhdmou. |
| L46 | `unmute` | Sound on. | El sout rja3. |
| L47 | `louder` | Louder. | A9wa. |
| L48 | `quieter` | Quieter. | Adh3ef. |
| L49 | `language` (spoken in the new language) | English. | Tounsi. |
| L50 | `unwell` (**needs the reviewer**) | Stop when it is safe. Call 190. | Wa9ef ki tabda fi amen. Kallem 190. |
| L51 | `call_help` | Calling 190 in five seconds. Say no to cancel. | Bech nkallem 190 ba3d khamsa secondes. 9oul le bech tlaghi. |
| L52 | `stop_listening` | I have stopped listening. Tap the screen to turn me back on. | Ma3adech nesma3. Enzel 3al écran bech traja3ni. |
| L53 | `thanks` | You're welcome. | Men ghir mziya. |
| L54 | `stop_car` | I cannot stop the car. Stop when it is safe. | Ma najamch nwa9ef el karhba. Wa9ef ki tabda fi amen. |
| L55 | `im_ok` said with no alert | There is no alert right now. | Ma famma 7atta alerte tawa. |
| L56 | `other` | I can only help with SALUS while you drive. | Wa9t tsou9, n3awnek ken fi SALUS. |
| L57 | nothing matched | I did not understand. | Ma fhemtech. |

`repeat` plays the previous line again and has no line of its own. For `sensors` with a sensor missing, the answer is L04, L05 or L06.

### Recording count

58 lines, plus 14 extra digit versions (L10, L11), 9 extra timer versions (L37) and 2 demo versions (L16, L51): **83 clips per language**. That is three more than the 80 first announced: the message to the emergency contact and the two demo versions. French is recorded from the same list.

## Part B. What people say to SALUS

### B1. Closed word list (SUSPECT to STOPPED)

No classifier here. The recogniser is told to listen only for these words and discards everything else. A word counts in any of the three languages whatever language is set.

| Word | English | French | Tunisian (draft) | Used in |
|---|---|---|---|---|
| digit | two … nine | deux … neuf | thnin … tes3a | ALERT, VERIFICATION |
| yes | yes | oui | ey, ih, na3am | STOPPED |
| no | no | non | le | STOPPED |
| next | next | suivant | ba3d, kammel | Coach |
| repeat | repeat, again | répète | 3awed | Coach |
| back | back | retour | arja3 | Coach |
| stop talking | stop talking | stop | oskot, yezzi | Coach |

Deliberately **not** on the list: "OK", "I'm OK", "ça va", "labes", "oui" during a challenge. They are too common on the radio and in conversation to count as an answer.

### B2. Intents in normal driving (17)

Only after the wake word, only in MONITORING. Examples are starting points for the keyword lists and for the test set; real Tunisian speech mixes all three languages inside one sentence, so examples do too.

| Intent | English examples | Tunisian examples (draft, with French mixed in) | Answer |
|---|---|---|---|
| `status` | Is everything OK? · Are you working? · Status | Kol chay labes? · Tekhdem? · Chnoua el 7ala? | L42 |
| `sensors` | Which sensors are working? · Is the camera on? | Les capteurs yekhdmou? · El caméra tekhdem? · Chnoua na9es? | L42 or L04 to L06 |
| `what_if_no_answer` | What happens if I don't answer? · What do you do if I pass out? | Chnoua ysir ken ma njewebch? · Ken dokht chnoua ta3mel? | L43 |
| `how_cancel` | How do I cancel a stop? · How do I stop the braking? · Don't stop the car | Kifech nlaghi el wa9fa? · Kifech nwa9ef el freinage? | L44 |
| `mute` | Mute · Be quiet | Oskot · Sakker el sout · Mode silencieux | L45 |
| `unmute` | Unmute · Sound on | Raja3 el sout · A7ki | L46 |
| `louder` | Louder · Turn it up | 3alli el sout · A9wa · Plus fort | L47 |
| `quieter` | Quieter · Turn it down | Na99es el sout · Chwaya · Moins fort | L48 |
| `repeat` | Repeat · Say that again · What? | 3awed · Chnoua 9olt? · Ma sma3tekch | previous line |
| `language` | Speak English · Switch to Tunisian · French please | A7ki bel tounsi · A7ki bel anglais · Parle français | L49 |
| `unwell` | I don't feel well · I feel dizzy · My chest hurts | Manich labes · Dayekh · Sadri youja3 fiya · Je me sens mal | L50 |
| `call_help` | Call for help · Call an ambulance · Call 190 | Kallem el is3af · Kallem 190 · Appelle le SAMU | L51 |
| `stop_listening` | Stop listening · Turn off the microphone | Ma3adech tesma3 · Sakker el micro | L52 |
| `thanks` | Thanks · Thank you | Ya3tik essa7a · Merci · Barcha chokr | L53 |
| `stop_car` | Stop the car · Pull over · Brake | Wa99ef el karhba · Freini | L54 |
| `im_ok` | I'm OK · I'm fine | Labes · Ça va · Ena labes | L55 |
| `other` | What's the weather? · Play music · Tell me a joke | Chnoua el ta9s? · 7ott musique | L56 |

### B3. Rules the classifier must respect

1. **No intent sends anything to the driver monitoring system.** `stop_car` and `im_ok` exist so that the two sentences people are most likely to try have a clear, harmless answer.
2. **When unsure, lean towards `unwell`.** Missing "my chest hurts" is worse than playing "Stop when it is safe. Call 190." to someone who asked about the weather. Any sentence containing a health keyword goes to `unwell` before anything else is considered.
3. **`call_help` always goes through the five-second countdown.** A misheard request must be cancellable by saying "no".
4. **Below a confidence threshold the answer is L57**, never a guess between two actions.
5. **Classification is off outside MONITORING.** In a challenge or in the coach only the closed list of B1 is heard.
6. The classifier's output is one name from the table above. It never produces text or speech.

### B4. Data to collect for the classifier

- Per intent and per language: at least 20 spoken examples from at least 10 speakers, in their own words, not read from this table. The table is for the keyword lists; the test set must be things people actually say.
- Recorded on a phone, in a parked car, in quiet and with the radio on.
- Negatives: the two hours of open speech already planned for the false-accept test (plan, B2). None of it should produce `call_help`.
- Reported per language: accuracy per intent, and separately how often `unwell` and `call_help` were missed and how often they fired wrongly.
- Each speaker signs consent for publication with the code (agreed 12 December).
