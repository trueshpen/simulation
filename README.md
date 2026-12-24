# Evolution simulation

A real-time, browser-based evolution simulation: a shared Flask/Socket.IO world
with herbivores, carnivores, crocodiles, food, inherited traits, and a river.
Creatures move around a 1000×1000 world, eat, reproduce, and evolve traits like
speed, vision range, and vision angle across generations. The river cuts through
the map and affects movement and vision. The browser UI is in Czech. The rules
are described here and configured in `server.py`.

## How it works

```
Browser (index.html + simulation.js)
    │  Socket.IO
    └─── Flask-SocketIO (server.py)
             │
             └─── Simulation loop (one tick every 100 ms, snapshots at 5 Hz)
                      ├─── Creature movement, energy, aging
                      ├─── Food spawning
                      ├─── Reproduction + mutation
                      └─── Predation (carnivores, crocodiles)
```

| File | Purpose |
| --- | --- |
| `server.py` | Flask-SocketIO server: full simulation logic and world state |
| `wsgi.py` | Entry point of the hosted service |
| `static/simulation.js` | Browser rendering: canvas drawing, Socket.IO client |
| `templates/index.html` | UI: canvas, stats panel, creature lists, history |
| `static/styles.css` | Styles |
| `requirements.txt` | Python dependencies |
| `tests/` | Python and client tests, local UI and performance previews |
| `scripts/` | Headless benchmark and live-world observer |
| `docs/` | Recorded measurements and screenshots |

Tech stack: Python 3 with Flask (web server), Flask-SocketIO (real-time
communication), and HTML5 Canvas (creature and world rendering).

## Run

```sh
python -m pip install -r requirements.txt
python server.py
```

Open http://localhost:5000. The first connection starts the world. Further
connections join the same world; Restart resets it for every connected browser.
The world stands still while [nobody watches](#nobody-watches).
Use a single server process: the world is stored in memory. The server explicitly
uses native threads, so eventlet is not required.

## World and species

### Map

- **Size:** 1000 × 1000 pixels.
- **River:** a 90 px wide sine-wave band across the map. Non-crocodiles move and
  see at half effectiveness in water and cross straight to the opposite bank.
- **Food:** 160 plants at the start, at most 550. About 70% of new plants grow
  close to the river banks.

### Species

| Species | Key traits |
| --- | --- |
| **Herbivore** (`herb`) | Eats plants only; reproduces frequently; mutation source for the other species |
| **Carnivore** (`carn`) | Eats adult herbivores and old carnivores; 1.1× speed and vision bonus; slower reproduction |
| **Crocodile** (`croc`) | River-tied apex predator; eats adult herbivores and carnivores and old crocodiles; hunts up to 30 px from water; 1.5× slower on land |

### Lifecycle

| Stage | Begins | Notes |
| --- | --- | --- |
| **Child** | at birth | Normal speed; cannot reproduce; is never prey |
| **Adult** | after 5 s (crocodiles 10 s) | 1.5× speed; can reproduce; can be hunted |
| **Old** | after the adult phase | 0.5× speed; old herbivores cannot reproduce; dies of old age |

Phase lengths, fasting limits and energy accounting are listed in
[Coexistence model](#coexistence-model). Movement, speed, vision, and direction
changes all cost energy every tick.

### Genetics and mutation

Traits are inherited from the parents with random mutation:

| Trait | Inheritance | Notes |
| --- | --- | --- |
| **Speed** | Average of parents ±10% | Initial range 2.2–4.4, capped at 25 |
| **Vision range** | See below | Energy cost scales with range and angle; capped at 100 px |
| **Vision angle** | Same as vision range | 90° default, limited to 30–150° |
| **Direction change** | Average of parents ±5% | 0.1–0.3 probability per tick |
| **Species** | Herbivore offspring: 2.5% carnivore, 1.5% crocodile | Predator pairs always have offspring of their own species |

**Vision inheritance:** parents without vision have a 10% chance of a child with
vision (25–40 px); one parent with vision passes on its own values ±10%; two
parents with vision pass on their average ±10%.

**Litter size:** 1 child 50%, 2 children 30%, 3 children 15%, 4 children 5%;
predators have at most 2.

## User interface

- **Canvas:** live world render with creatures, food, and river.
- **Stats panel** (right column): time, live counts for herbivores, carnivores,
  crocodiles and food, average vision and speed.
- **Creature lists:** one scrollable table per species with persistent IDs, age,
  speed, and vision.
- **History:** one row every 15 seconds, newest at the top; columns: time, counts
  of the three species, number of creatures with vision, average vision range and
  angle.
- **Restart button:** resets the world to its initial state for everyone.

## Verification

```sh
python -m unittest discover -s tests -v
node --test tests/test_client.cjs
python scripts/benchmark_simulation.py --seeds 0 1 2 --seconds 3600 --sample-interval 600 --workers 3 --progress
python scripts/benchmark_simulation.py --seeds 3 4 5 6 7 8 9 --seconds 1800 --sample-interval 600 --workers 3 --progress
```

The headless benchmark runs fixed simulation ticks without real-time sleeps.
It reports each species' minimum population and proportion of time present after
an explicit 300-second establishment period. `lineage_births` counts offspring
of parents of the same species, separately from predator mutations in herbivore
litters. Samples retain these counters to distinguish established breeding
populations from occasional new mutants. It also records energy, speed, food,
causes of death, total extinction, and loss of herbivore breeding capacity.

`--workers` defaults to 1; `--progress` writes intermediate samples to stderr.
Python tests use the standard library; client tests use Node's built-in runner.
GitHub runs both on every pull request (`.github/workflows/tests.yml`) and again before every deployment.
The original herbivore-only validation is historical evidence in
[docs/balance-results.json](docs/balance-results.json), not evidence for the new
coexistence model.

Validation on 2026-11-13 (Python 3.13): all three one-hour runs and all seven
half-hour holdout runs retained every species continuously after the five-minute
establishment period. Across those measured ticks, the populations never fell
below 127 herbivores, 25 carnivores or 21 crocodiles. Both predator lineages
continued reproducing beyond the first ten minutes in every run.

| Seed | Simulated duration | Final herbivores | Final carnivores | Final crocodiles |
| --- | ---: | ---: | ---: | ---: |
| 0 | 60 minutes | 186 | 38 | 43 |
| 1 | 60 minutes | 158 | 26 | 38 |
| 2 | 60 minutes | 208 | 40 | 42 |

Full observations: [hour-long runs](docs/coexistence-results.jsonl) and
[holdout runs](docs/coexistence-holdout-results.jsonl). The extinction dialog,
drying landscape and successful restart were also checked in a real browser.
These results are finite seeded experiments, not a guarantee of perpetual
coexistence.

To inspect the extinction UI locally:

```sh
python tests/serve_ui_preview.py --extinction
```

Open http://127.0.0.1:5058. This test-only fixture exhausts the first population
after two seconds. Restart starts a normal world. It is not used by `server.py`.

## Coexistence model

The earlier model kept pushing inherited speed and sight upward by an average
5% per generation while food intake had a fixed ceiling. Predator lifetimes also
ended soon after their first litters, and blind predators could not actively find
food or mates. Helping only herbivores did not establish persistent predator
populations.

The current model changes those mechanisms together:

- Trait mutations are symmetric, from 0.9 to 1.1 times the parents' average.
  Natural selection can still change traits, but there is no mandatory upward
  drift in metabolic demands.
- Two independent plant-growth attempts occur per tick, each with probability
  0.7, with a shared cap of 550 plants. All plants grow on land.
- Herbivore litters mutate into carnivores with probability 2.5% and crocodiles
  with probability 1.5%. These are ordinary offspring funded by their parents.
  Long-lived predators need less mutation pressure than the old 8%/4% rates.
- Predators use nearby scent/vibration cues even without inherited sight:
  carnivores detect prey within 160 pixels and crocodiles within 120. Mate cues
  reach 220/250 pixels respectively. Crocodile hunting remains restricted to
  water and its immediate banks. Vision still has its inherited cone and cost.
- Sated predators rest. Idle crocodiles wait in water, conserving energy between
  prey encounters. Reproduction and mate-seeking require at least six living
  herbivores per existing predator of that species, in addition to energy,
  maturity, distance and cooldown. Scarce prey therefore suppresses predator
  births and unnecessary mate-seeking without protecting any animal from death.

| Species | Metabolic multiplier | Maximum adult phase | Old-age duration |
| --- | ---: | ---: | ---: |
| Herbivore | 0.60 | 80 seconds, or three litters | 30 seconds |
| Carnivore | 0.25 | 120 seconds | 30 seconds |
| Crocodile | 0.10 | 240 seconds | 60 seconds |

Maturation takes 5 seconds, or 10 for crocodiles. Age is measured independently
of reproduction, so an isolated animal is not immortal. Old herbivores are
infertile; old predators remain fertile until death. The fasting timeout is
20 seconds divided by the species' metabolic multiplier, and applies only below
50 stored energy. Zero energy is fatal after that tick's feeding opportunity.

Energy accounting remains bounded:

- Movement/speed/vision costs are 0.02/0.01/0.003 per tick, scaled by the species'
  metabolism. Movement is charged for the actual step, stopping at the target.
- Each parent pays 20 per herbivore offspring or 35 per predator offspring and
  keeps at least 30 in reserve. Offspring receive exactly that transfer, even
  when species mutates; affordable litter size depends on both parents.
- Predators receive at most 70 energy per kill and no more than the prey contains.
  Feeding has a six-second cooldown and stops at 70 energy. Plants give 30 energy
  with a three-second cooldown. Stored energy is capped at 150.
- New sight mutations start at 25-40 pixels, beyond the 20-pixel feeding radius,
  and inherited sight is capped at 100. Hungry small herds forage instead of
  gathering around infertile or hungry partners.

The only external energy input is plant growth after the initial population.
There is no automatic animal reseeding, protected population floor, automatic
restart after extinction, or immunity for the last survivors. Extinction remains possible in a
stochastic closed ecosystem; benchmark results describe particular seeds and
simulation durations rather than an indefinite guarantee.

## Extinction and restart

The server marks the world extinct on the tick when its last creature dies,
writes one final history row, and stops time, food growth, simulation updates
and subsequent log rows. Reconnecting cannot revive that world; an explicit
restart creates a new one.

Any visitor may restart the shared world, but only once per 60 seconds for all
visitors together (`RESTART_COOLDOWN`). An earlier request is refused and the
Restart button counts down the remaining seconds. An extinct world can always be
restarted. Visitors have no pause button.

The browser displays a native modal dialog with the elapsed lifetime and a restart
button. Independently of the frozen model, the canvas turns to sand over 24
seconds: plants fade, the river dries, and six rotating tumbleweeds drift across
the landscape. Reduced-motion preferences render a static desert. Restart cancels
the animation, closes the dialog, resets the lists and history, and restores the
river. The button waits for the server response and reports connection failures.

![Extinction dialog and desert](docs/extinction-preview.jpg)

## Runtime behavior

Movement, aging, feeding, reproduction, statistics and display time use fixed
0.1-second simulation ticks. Pauses or slow rendering cannot age animals without
moving them. A slow server slows the whole model rather than starving animals on
wall-clock time.

### Nobody watches

The world runs only while at least one page is connected. 30 seconds after the
last one has left (`EMPTY_GRACE`), so that a page reload does not matter, the
simulation thread ends and the server computes nothing. The next visitor starts
it again and the world continues exactly where it stopped: it counts its own
ticks, so time without visitors does not age or starve anybody. After a restart
of the service nothing is computed until the first visitor.

A page in a hidden browser tab does not count: it disconnects and connects again
when it becomes visible. A page that vanishes without saying goodbye (lost
network, sleeping computer) is dropped when it stops answering the Socket.IO
pings, after about 45 seconds.

### Loop and searches

One lock serializes ticks, restarts, snapshots and broadcasts. Connecting never
resets the world or consumes other clients' history. The client uses a world ID
to reset after shared restarts and deduplicates reconnect history. Both sides
retain the latest 150 history rows.

An error inside a tick is logged and the loop carries on with the next tick. If
50 ticks in a row fail (5 seconds), the server starts a new world, because the
old one cannot recover. Repeated errors are logged once per 50 failed ticks.

Food and creature searches use spatial indexes. Creature cells are updated after
movement and predation; equivalence tests compare indexed and full-list searches
using the same random seed. Reproduction counts are shared within a tick rather
than repeatedly scanning the whole population for each possible pair.

## Deployment

A push to `main` is deployed automatically once the tests pass
(`.github/workflows/deploy.yml`). `wsgi.py` is the entry point for running the
simulation as a service behind a reverse proxy. The service restarts only when the
files below changed, and the previous files come back if it does not answer. The
rest of this section describes a deployment by hand.

Deploy `server.py`, `wsgi.py`, `requirements.txt`, `templates/` and `static/`
together, retaining the existing virtual environment, then restart the service.
The launcher must not monkey-patch with eventlet or initialize a second loop:
the first Socket.IO connection owns world initialization. A service restart
discards the in-memory world; browser reconnects join the newly started world.

Before replacing runtime files, back up the current files and launcher. Verify
the candidate with the production Python environment, then check the service,
public HTTPS assets, and Socket.IO connection after restarting. Reload existing
browser tabs so they use the matching client and server versions.

## Rendering and transport performance

The model still advances ten 0.1-second ticks per second. Regular network
snapshots are sent every second tick (5 Hz); extinction, connect and restart
responses are immediate. Plants never move, so a page gets all of them only on
connect and in a new world; other snapshots carry just the changes (`foodAdded`,
`foodRemoved`). After a failed broadcast the next one is complete again.
Coordinates are rounded to 0.01 pixels only in outgoing
snapshots. Internal energy, traits, movement and random decisions retain their
full precision. Every server process also has a unique world-ID prefix, so a
service restart cannot accidentally reuse a browser's previous history ID.

The client uses animation frames to interpolate positions and shortest-angle
turns between received states, without extrapolating past the latest state.
The river/background is cached, grass is drawn in one batch, statistics and
creature tables refresh at most twice per second, and table rows are retained
by creature ID. Hidden tabs stop drawing; reduced-motion preferences disable
interpolation. Extinction and restart still update the dialog and lists at once.

A comparison of the same seeded population cut estimated JSON traffic by about
67%, from roughly 0.95 MB/s to 0.31 MB/s. The complete internal world and random
state were identical after 300 simulated seconds. See
[transport measurements](docs/transport-performance.json). In December 2026
it fell by another 30%, from about 280 to 198 KiB/s (six seeded worlds, simulated
minutes 5 to 10), by leaving out values no page reads and plants that did not change.

The browser replay with 330 creatures reduced removed table rows from 17,160
to 14 over 30 seconds. The browser window was minimized during the animation
measurements, so their FPS values are throttled and are **not** evidence of
foreground frame rate. Raw results are in
[browser measurements](docs/browser-performance.json).

To capture a live world without restarting it (requires the optional
`python-socketio[client]` dependencies):

```sh
python scripts/observe_live.py --seconds 905 --output docs/live-observation.jsonl --snapshot live-snapshot.json
```

The observer records every received population in its minima, retains server
history rows, and reports stale data, disconnections and changes of world.
Use `continuous_observation` and the simulation-time span when judging a run;
wall-clock duration alone can include a sleeping or disconnected computer.
It can run directly on the server with `--url http://127.0.0.1:<port>` to avoid that
dependency. The interrupted local recording from November 13 is not a completed
15-minute observation.

On November 14 the observer ran on the production host for 905 seconds with no
restart or disconnect: 9,043 snapshots covered 904.2 simulated seconds, from
263.2 s to 1167.4 s. All three species remained present. Observed minima were
149 herbivores, 32 carnivores and 29 crocodiles; final populations were
186 / 37 / 41. The maximum gap between updates was 159.41 ms. Raw records:
[production observation](docs/live-observation-20261114.jsonl).
The optimization was deployed only after this observation completed; it changes
rendering/serialization, not ecology.

After deployment, a separate 60-second observation confirmed 5.02 updates/s,
no disconnections, and 59.9 seconds of simulation progress. All species were
present at its end (151 / 46 / 32); mean JSON traffic was 269.48 KiB/s for that
particular changing population. This short run verifies transport behavior,
not a second long-term ecology test. See
[post-deployment observation](docs/post-optimization-observation-20261114.jsonl).
The service was active without restarts or error-level journal entries, and
public asset hashes matched the local files.

To compare browser work using a captured snapshot and an archived client:

```sh
python tests/serve_performance_preview.py --snapshot live-snapshot.json --baseline path/to/previous-simulation.js
```

Open `http://127.0.0.1:5059/?mode=baseline`, then `?mode=optimized`. Each local
fixture displays its measurements after 30 seconds. Keep the window visible for
a meaningful frame-rate comparison. The fixture never changes the live world.

## Recent Activity

<!-- AUTO-GENERATED: START -->
*Auto-maintained by the nightly README agent. This block is refreshed only when new commits land in the repo.*

**Last reflected change:** 2026-12-24T02:08:18Z

**Project status:** Active — git remote: https://github.com/trueshpen/simulation
<!-- AUTO-GENERATED: END -->
