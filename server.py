import os
import random
import math
import time
import logging
import threading
import uuid
from collections import Counter, deque
from flask import Flask, render_template, request
from flask_socketio import SocketIO

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = Flask(__name__)
socketio = SocketIO(app, async_mode='threading')
_process_id = uuid.uuid4().hex

# World
MAP_SIZE = 1000
MAX_FOOD = 550
FOOD_SPAWN_RATE = 0.70
FOOD_GROWTH_ATTEMPTS = 2
INITIAL_FOOD = 160
INITIAL_CREATURES = 20
INITIAL_SPEED_RANGE = (2.2, 4.4)

# Creature lifecycle (seconds)
MATURATION_TIME = 5
OLD_AGE_DURATION = 30
STARVATION_TIME = 20
REPRODUCTION_COOLDOWN_HERB = 2.0   # herbivores reproduce often
REPRODUCTION_COOLDOWN_PRED = 5.0   # carn / croc much slower

# Energy costs / rewards
REPRODUCTION_COST_HERB = 20
REPRODUCTION_COST_PRED = 35
REPRODUCTION_RESERVE = 30
MAX_ENERGY = 150
HERB_LITTER_LIMIT = 3
MOVEMENT_COST = 0.02
VISION_COST = 0.003  # per tick per (range * angle / default_angle)
SPEED_COST = 0.01
DIRECTION_CHANGE_COST = 0.05
FOOD_ENERGY = 30
PREY_ENERGY = 70
EAT_COOLDOWN_HERB = 3.0   # herbivore "sytost"
EAT_COOLDOWN_PRED = 6.0   # carnivore + crocodile "sytost" — slower predation
HUNGRY_ENERGY = 50         # below this, creature only chases food
PRED_FULL_ENERGY = 70      # carn / croc at this energy skips a kill
SPECIES_METABOLISM = {'herb': 0.6, 'carn': 0.25, 'croc': 0.10}
ADULT_DURATION = {'herb': 80, 'carn': 120, 'croc': 240}
PREDATOR_SENSE_RANGE = {'carn': 160, 'croc': 120}
MATE_SENSE_RANGE = {'carn': 220, 'croc': 250}
PREY_PER_BREEDING_PREDATOR = 6

# Species multipliers (runtime, on top of genetic speed/vision).
CARNIVORE_SPEED_BONUS = 1.10
CARNIVORE_VISION_BONUS = 1.10

# Interaction radii
EAT_RADIUS = 20
ATTACK_RADIUS = 18
REPRODUCTION_RADIUS = 50

# Initial spawn: cluster creatures near map center so they can find
# each other to reproduce before dying.
INITIAL_CLUSTER_RADIUS = 190

# Species
SPECIES_HERB = 'herb'
SPECIES_CARN = 'carn'
SPECIES_CROC = 'croc'

# Mutation rules — per-child species roll for herbivore parents.
CARNIVORE_CHANCE = 0.025
CROCODILE_CHANCE = 0.015
VISION_CHANCE_NONE = 0.1
VISION_RANGE_NONE = (25, 40)  # sight must reach beyond the 20 px feeding radius
DIRECTION_CHANGE_MUTATION = 0.05

# River: a sine-wave band across the map. Same parameters used on the client.
RIVER_AMPLITUDE = 90
RIVER_FREQUENCY = 0.008
RIVER_BASE_Y = 500       # MAP_SIZE / 2
RIVER_HALF_WIDTH = 45    # 90 px wide river
CROC_HUNT_LAND_RANGE = 30  # crocs can hunt up to this far from water

# Water modifiers
WATER_SPEED_MOD = 0.5    # non-croc 2× slower in water
WATER_VISION_MOD = 0.5   # non-croc 2× shorter vision in water
CROC_LAND_SPEED_MOD = 1.0 / 1.5  # croc 1.5× slower on land

# Crocodile maturation and old-age duration are twice as long.
CROC_AGING_MULT = 2.0


def river_center_y(x):
    return RIVER_BASE_Y + RIVER_AMPLITUDE * math.sin(x * RIVER_FREQUENCY)


def is_water(x, y):
    return abs(y - river_center_y(x)) < RIVER_HALF_WIDTH


def is_in_or_near_water(x, y):
    return abs(y - river_center_y(x)) < RIVER_HALF_WIDTH + CROC_HUNT_LAND_RANGE

# Per-trait mutation: child = avg_of_parents * uniform(MUTATION_LOW, MUTATION_HIGH)
MUTATION_LOW = 0.9
MUTATION_HIGH = 1.1

# Vision geometry
DEFAULT_VISION_ANGLE = math.pi / 4         # 45 deg half-cone = 90 deg total
MAX_VISION_ANGLE = 5 * math.pi / 12        # 75 deg half-cone = 150 deg total
MIN_VISION_ANGLE = math.pi / 12            # 15 deg half-cone = 30 deg total
MAX_VISION_RANGE = 100
MAX_SPEED = 25                              # cap so long runs don't explode to 100+

# Litter size distribution: 1 child 50%, 2 30%, 3 15%, 4 5%
LITTER_CUMULATIVE = [(0.50, 1), (0.80, 2), (0.95, 3), (1.00, 4)]


def sample_litter_size():
    r = random.random()
    for threshold, count in LITTER_CUMULATIVE:
        if r < threshold:
            return count
    return 1

# Globals
creatures = []
foods = []
simulation_running = False
TICK_SECONDS = 0.1
SNAPSHOT_INTERVAL_TICKS = 2  # 5 Hz transport; the model remains at 10 Hz.
MAX_FAILED_TICKS = 50  # 5 s of consecutive errors: the world is beyond repair.
EMPTY_GRACE = 30  # seconds the world keeps running after the last visitor left
_simulation_tick = 0
_simulation_id = 0
_next_creature_id = 0
_next_food_id = 0
_state_lock = threading.RLock()
_simulation_task = None  # the only simulation thread; None while nobody watches
_visitors = set()  # Socket.IO session IDs of pages that got the complete state
# Plants (by ID) as every connected page has them. None: no page can build on
# the previous broadcast, so the next one carries every plant.
_sent_food = None
RESTART_COOLDOWN = 60  # seconds between visitors' restarts of a living world
_last_restart = None
_deaths = Counter()
_births = Counter()
_lineage_births = Counter()
simulation_extinct = False

# Event log (flushed into every broadcast) — only periodic stat snapshot
_events = []
_history = deque(maxlen=150)
_last_stats_time = 0.0
STATS_INTERVAL = 15.0


def sim_elapsed():
    return round(_simulation_tick * TICK_SECONDS, 8)


def maybe_log_stats(force=False):
    global _last_stats_time
    now = sim_elapsed()
    if not force and now - _last_stats_time < STATS_INTERVAL:
        return
    _last_stats_time = now
    event = {'type': 'stat', 't': now, 'food': len(foods),
             'deaths': dict(_deaths)}
    if not creatures:
        event['empty'] = True
        _events.append(event)
        _history.append(event)
        return
    herb = sum(1 for c in creatures if c.species == SPECIES_HERB)
    carn = sum(1 for c in creatures if c.species == SPECIES_CARN)
    croc = sum(1 for c in creatures if c.species == SPECIES_CROC)
    with_vision = [c for c in creatures if c.vision_range > 0]
    avg_dist = sum(c.effective_vision_range() for c in with_vision) / len(with_vision) if with_vision else 0
    avg_angle = sum(c.vision_angle for c in with_vision) / len(with_vision) if with_vision else 0
    event.update({
        'herb': herb,
        'carn': carn,
        'croc': croc,
        'visionCount': len(with_vision),
        'visionDist': avg_dist,
        'visionAngleDeg': math.degrees(2 * avg_angle),
    })
    _events.append(event)
    _history.append(event)


def normalize_angle(a):
    return (a + math.pi) % (2 * math.pi) - math.pi


def spawn_food():
    global _next_food_id
    if len(foods) >= MAX_FOOD or random.random() >= FOOD_SPAWN_RATE:
        return
    # 70% bias toward riverbank (more grass near water), 30% anywhere on land.
    for _ in range(8):
        x = random.uniform(0, MAP_SIZE)
        if random.random() < 0.7:
            rcy = river_center_y(x)
            sign = random.choice([-1, 1])
            offset = random.uniform(RIVER_HALF_WIDTH + 5, RIVER_HALF_WIDTH + 90)
            y = rcy + offset * sign
        else:
            y = random.uniform(0, MAP_SIZE)
        if 0 <= y <= MAP_SIZE and not is_water(x, y):
            _next_food_id += 1
            foods.append({'id': _next_food_id, 'x': x, 'y': y})
            return


class FoodIndex:
    """Limit food searches to nearby cells while preserving list order."""

    CELL_SIZE = 50

    def __init__(self, food_list):
        self.cells = {}
        self.consumed = set()
        for order, food in enumerate(food_list):
            cell = (int(food['x'] // self.CELL_SIZE), int(food['y'] // self.CELL_SIZE))
            self.cells.setdefault(cell, []).append((order, food))

    def nearby(self, x, y, radius):
        candidates = []
        for cx in range(math.floor((x - radius) / self.CELL_SIZE),
                        math.floor((x + radius) / self.CELL_SIZE) + 1):
            for cy in range(math.floor((y - radius) / self.CELL_SIZE),
                            math.floor((y + radius) / self.CELL_SIZE) + 1):
                candidates.extend(self.cells.get((cx, cy), ()))
        return [food for _, food in sorted(candidates, key=lambda item: item[0])
                if id(food) not in self.consumed]

    def remove(self, food):
        self.consumed.add(id(food))


class CreatureIndex:
    """Mutable local neighborhoods for movement, predation and mating."""

    CELL_SIZE = 80

    def __init__(self, creature_list):
        self.cells = {}
        self.locations = {}
        self.orders = {}
        self.counts = Counter()
        for order, c in enumerate(creature_list):
            if c.alive:
                self.orders[c.id] = order
                self.counts[c.species] += 1
                self.update(c)

    def update(self, c):
        cell = (int(c.x // self.CELL_SIZE), int(c.y // self.CELL_SIZE))
        old_cell = self.locations.get(c.id)
        if cell == old_cell:
            return
        if old_cell is not None:
            self.cells[old_cell].pop(c.id, None)
        self.cells.setdefault(cell, {})[c.id] = c
        self.locations[c.id] = cell

    def remove(self, c):
        cell = self.locations.pop(c.id, None)
        if cell is not None:
            self.cells[cell].pop(c.id, None)
            self.counts[c.species] -= 1

    def nearby(self, x, y, radius):
        candidates = []
        for cx in range(math.floor((x - radius) / self.CELL_SIZE), math.floor((x + radius) / self.CELL_SIZE) + 1):
            for cy in range(math.floor((y - radius) / self.CELL_SIZE), math.floor((y + radius) / self.CELL_SIZE) + 1):
                candidates.extend(self.cells.get((cx, cy), {}).values())
        return sorted(candidates, key=lambda c: self.orders[c.id])


class Creature:
    def __init__(self, x, y, speed=3, direction_change=0.2,
                 vision_range=0, vision_angle=0, species=SPECIES_HERB):
        global _next_creature_id
        _next_creature_id += 1
        self.id = _next_creature_id
        self.x = x
        self.y = y
        self.speed = speed
        self.direction_change = direction_change
        self.vision_range = vision_range
        self.vision_angle = vision_angle
        self.species = species
        self.energy = 100
        self.direction = random.uniform(-math.pi, math.pi)
        self.last_reproduction = 0
        self.reproduction_count = 0
        self.last_food = sim_elapsed()
        self.is_adult = False
        self.is_old = False
        self.old_time = None
        self.creation_time = sim_elapsed()
        self.alive = True
        self.death_reason = None
        # River-crossing state. None when on land or in water but not crossing.
        self.river_crossing = None  # 'south' | 'north' | None

    @property
    def is_carnivore(self):
        return self.species == SPECIES_CARN

    def die(self, reason):
        if self.alive:
            self.alive = False
            self.death_reason = reason
            _deaths[reason] += 1

    @property
    def is_crocodile(self):
        return self.species == SPECIES_CROC

    @property
    def is_predator(self):
        return self.species in (SPECIES_CARN, SPECIES_CROC)

    def maturation_time(self):
        return MATURATION_TIME * (CROC_AGING_MULT if self.is_crocodile else 1.0)

    def old_age_duration(self):
        return OLD_AGE_DURATION * (CROC_AGING_MULT if self.is_crocodile else 1.0)

    def starvation_time(self):
        return STARVATION_TIME / SPECIES_METABOLISM[self.species]

    def age_multiplier(self):
        if self.is_old:
            return 0.5
        if self.is_adult:
            return 1.5
        return 1.0

    def position_speed_mod(self):
        in_w = is_water(self.x, self.y)
        if self.is_crocodile:
            return 1.0 if in_w else CROC_LAND_SPEED_MOD
        return WATER_SPEED_MOD if in_w else 1.0

    def position_vision_mod(self):
        if self.is_crocodile:
            return 1.0
        return WATER_VISION_MOD if is_water(self.x, self.y) else 1.0

    def species_speed_bonus(self):
        if self.is_carnivore:
            return CARNIVORE_SPEED_BONUS
        return 1.0  # crocs use only land/water modifier

    def species_vision_bonus(self):
        if self.is_carnivore:
            return CARNIVORE_VISION_BONUS
        return 1.0

    def effective_speed(self):
        return self.speed * self.species_speed_bonus() * self.position_speed_mod()

    def effective_vision_range(self):
        return self.vision_range * self.species_vision_bonus() * self.position_vision_mod()

    def move(self, target_xy=None):
        distance = float('inf')
        if target_xy is not None:
            tx, ty = target_xy
            distance = math.hypot(tx - self.x, ty - self.y)
            self.direction = math.atan2(ty - self.y, tx - self.x)
        elif random.random() < self.direction_change:
            self.direction += random.uniform(-math.pi / 4, math.pi / 4)

        self.direction = normalize_angle(self.direction)

        mult = self.age_multiplier()
        eff_speed = self.effective_speed()
        step = min(distance, eff_speed * mult)
        self.x += math.cos(self.direction) * step
        self.y += math.sin(self.direction) * step

        if self.x < 0:
            self.x = 0
            self.direction = normalize_angle(math.pi - self.direction)
        elif self.x > MAP_SIZE:
            self.x = MAP_SIZE
            self.direction = normalize_angle(math.pi - self.direction)
        if self.y < 0:
            self.y = 0
            self.direction = normalize_angle(-self.direction)
        elif self.y > MAP_SIZE:
            self.y = MAP_SIZE
            self.direction = normalize_angle(-self.direction)

        cost = MOVEMENT_COST * step
        if self.vision_range > 0:
            # Cost scales with both effective range and angle (normalized so
            # that a default 90° cone at range R costs VISION_COST * R).
            cost += VISION_COST * self.effective_vision_range() * (self.vision_angle / DEFAULT_VISION_ANGLE)
        cost += SPEED_COST * eff_speed
        cost += DIRECTION_CHANGE_COST * self.direction_change
        self.energy -= cost * SPECIES_METABOLISM[self.species]
        if self.energy < 0:
            self.energy = 0

    def maybe_river_crossing(self, target):
        """When a non-croc steps into water, force it to walk straight to the
        opposite bank instead of swimming around. Resets when it leaves the
        water again."""
        if self.is_crocodile:
            return target
        if not is_water(self.x, self.y):
            self.river_crossing = None
            return target
        # In water — pick a target shore if not already crossing.
        if self.river_crossing is None:
            rcy = river_center_y(self.x)
            self.river_crossing = 'south' if self.y < rcy else 'north'
        rcy = river_center_y(self.x)
        if self.river_crossing == 'south':
            return (self.x, rcy + RIVER_HALF_WIDTH + 20)
        else:
            return (self.x, rcy - RIVER_HALF_WIDTH - 20)

    def can_see(self, target_x, target_y, vision_range=None):
        if self.vision_range <= 0:
            return False
        dx = target_x - self.x
        dy = target_y - self.y
        distance = math.hypot(dx, dy)
        if distance > (self.effective_vision_range() if vision_range is None else vision_range):
            return False
        diff = abs(normalize_angle(math.atan2(dy, dx) - self.direction))
        return diff <= self.vision_angle

    def is_prey_for(self, predator):
        """Whether `self` can be eaten by `predator`.

        Rules per predator species:
          - carnivore: any adult herbivore (incl. old); old carnivores; not crocs.
          - crocodile: any adult herbivore or carnivore; old crocodiles only.

        Children are never prey.
        """
        if self is predator or not self.alive or not self.is_adult:
            return False
        if predator.is_crocodile:
            if self.is_crocodile:
                return self.is_old
            return True  # crocs eat any adult herb/carn
        if predator.is_carnivore:
            if self.species == SPECIES_HERB:
                return True
            if self.species == SPECIES_CARN:
                return self.is_old
            return False  # carns don't hunt crocs
        return False  # herbs don't hunt

    def is_hungry(self):
        return self.energy < HUNGRY_ENERGY

    def can_mate(self):
        """Whether this creature is eligible to seek or accept a mate."""
        if not self.alive or not self.is_adult:
            return False
        # Old predators remain fertile; old herbivores do not.
        if self.is_old and not self.is_predator:
            return False
        return True

    def ready_to_mate(self, now, population_counts=None):
        cooldown = REPRODUCTION_COOLDOWN_PRED if self.is_predator else REPRODUCTION_COOLDOWN_HERB
        cost = REPRODUCTION_COST_PRED if self.is_predator else REPRODUCTION_COST_HERB
        ready = (self.can_mate() and self.energy >= cost + REPRODUCTION_RESERVE
                 and now - self.last_reproduction + 1e-9 >= cooldown)
        if ready and self.is_predator:
            if population_counts is None:
                population_counts = Counter(c.species for c in creatures if c.alive)
            ready = population_counts[SPECIES_HERB] >= PREY_PER_BREEDING_PREDATOR * population_counts[self.species]
        return ready

    def find_target(self, food_list, creature_list, food_index=None, creature_index=None):
        """Pick who/what to walk toward this tick.
        Herbivores and carnivores flee from their predators when seen.
        Hungry creatures only look for food; satisfied creatures pick the
        closer of food/mate. Crocodiles, when otherwise idle, head to water.
        """
        # Predator flee for non-crocs (sighted only)
        if not self.is_crocodile and self.is_adult and self.vision_range > 0:
            nearby = creature_index.nearby(self.x, self.y, self.effective_vision_range()) if creature_index else creature_list
            predator = self._scan_predator(nearby)
            if predator is not None:
                return (self.x + (self.x - predator.x),
                        self.y + (self.y - predator.y))

        target = None
        if self.vision_range > 0 or self.is_predator:
            food_target, food_dist = None, float('inf')
            if self.energy < (PRED_FULL_ENERGY if self.is_predator else MAX_ENERGY - FOOD_ENERGY):
                food_range = max(self.effective_vision_range(), PREDATOR_SENSE_RANGE.get(self.species, 0))
                nearby = creature_index.nearby(self.x, self.y, food_range) if creature_index and self.is_predator else creature_list
                food_target, food_dist = self._scan_food(food_list, nearby, food_index)
            if self.is_hungry():
                target = food_target
            else:
                counts = creature_index.counts if creature_index else Counter(c.species for c in creature_list if c.alive)
                mate_target, mate_dist = None, float('inf')
                if self.ready_to_mate(sim_elapsed(), counts):
                    mate_range = max(self.effective_vision_range(), MATE_SENSE_RANGE.get(self.species, 0))
                    nearby = creature_index.nearby(self.x, self.y, mate_range) if creature_index else creature_list
                    mate_target, mate_dist = self._scan_mate(nearby, counts)
                if food_target is None:
                    target = mate_target
                elif mate_target is None:
                    target = food_target
                else:
                    target = food_target if food_dist <= mate_dist else mate_target

        # Rescue herd: only for non-crocs, only when the species is nearly
        # extinct (≤ 5 individuals). Crocs use water homing instead so they
        # never drift away from the river.
        small_population = creature_index is None or creature_index.counts[self.species] <= 5
        if target is None and small_population and not self.is_crocodile and not self.is_hungry() and self.can_mate():
            same = [c for c in creature_list
                    if c.alive and c.species == self.species]
            if len(same) <= 5:
                mates = [c for c in same if c is not self and c.can_mate() and not c.is_hungry()]
                if mates:
                    mate = min(mates, key=lambda c: math.hypot(c.x - self.x, c.y - self.y))
                    target = (mate.x, mate.y)

        # Crocodile homing: walk to the river when otherwise idle.
        if target is None and self.is_crocodile and not is_water(self.x, self.y):
            return (self.x, river_center_y(self.x))

        # Sated hunters rest; crocodiles also wait in water for passing prey.
        if target is None and self.is_predator and (not self.is_hungry() or self.is_crocodile):
            return (self.x, self.y)

        return target

    def _scan_predator(self, creature_list):
        """Nearest visible predator that can actually eat this creature."""
        nearest = None
        min_dist = float('inf')
        vision_range = self.effective_vision_range()
        for other in creature_list:
            if not other.alive:
                continue
            if not self.is_prey_for(other):
                continue
            if not self.can_see(other.x, other.y, vision_range):
                continue
            d = math.hypot(other.x - self.x, other.y - self.y)
            if d < min_dist:
                min_dist = d
                nearest = other
        return nearest

    def _scan_food(self, food_list, creature_list, food_index=None):
        best = None
        best_dist = float('inf')
        if self.energy >= (PRED_FULL_ENERGY if self.is_predator else MAX_ENERGY - FOOD_ENERGY):
            return best, best_dist
        vision_range = self.effective_vision_range()
        if self.is_predator:
            # Crocs only hunt when in water or close to it.
            if self.is_crocodile and not is_in_or_near_water(self.x, self.y):
                return None, float('inf')
            for other in creature_list:
                if not other.is_prey_for(self):
                    continue
                # Crocs don't chase prey that's already too far from water.
                if self.is_crocodile and not is_in_or_near_water(other.x, other.y):
                    continue
                distance = math.hypot(other.x - self.x, other.y - self.y)
                if distance > PREDATOR_SENSE_RANGE[self.species] and not self.can_see(other.x, other.y, vision_range):
                    continue
                d = math.hypot(other.x - self.x, other.y - self.y)
                if d < best_dist:
                    best_dist = d
                    best = (other.x, other.y)
        else:
            nearby_food = food_index.nearby(self.x, self.y, vision_range) if food_index else food_list
            for food in nearby_food:
                if not self.can_see(food['x'], food['y'], vision_range):
                    continue
                d = math.hypot(food['x'] - self.x, food['y'] - self.y)
                if d < best_dist:
                    best_dist = d
                    best = (food['x'], food['y'])
        return best, best_dist

    def _scan_mate(self, creature_list, population_counts=None):
        now = sim_elapsed()
        if not self.ready_to_mate(now, population_counts):
            return None, float('inf')
        # Crocs only seek mates while themselves in/near water, so they
        # don't go wandering across dry land chasing a partner.
        if self.is_crocodile and not is_in_or_near_water(self.x, self.y):
            return None, float('inf')
        best = None
        best_dist = float('inf')
        vision_range = self.effective_vision_range()
        for other in creature_list:
            if other is self or not other.alive:
                continue
            if other.species != self.species:
                continue
            if not other.ready_to_mate(now, population_counts):
                continue
            # Crocs ignore mates that are too far from water.
            if self.is_crocodile and not is_in_or_near_water(other.x, other.y):
                continue
            distance = math.hypot(other.x - self.x, other.y - self.y)
            if not self.can_see(other.x, other.y, vision_range) and distance > MATE_SENSE_RANGE.get(self.species, 0):
                continue
            d = math.hypot(other.x - self.x, other.y - self.y)
            if d < best_dist:
                best_dist = d
                best = (other.x, other.y)
        return best, best_dist

    def try_eat(self, food_list, creature_list, food_index=None, creature_index=None):
        """Consume food/prey within touch range. Mutates food_list and marks prey dead."""
        now = sim_elapsed()
        if not self.alive:
            return False
        cooldown = EAT_COOLDOWN_PRED if self.is_predator else EAT_COOLDOWN_HERB
        if now - self.last_food + 1e-9 < cooldown:
            return False
        if self.is_predator:
            # Predator satiety.
            if self.energy >= PRED_FULL_ENERGY:
                return False
            # Crocs only attack when in/near water.
            if self.is_crocodile and not is_in_or_near_water(self.x, self.y):
                return False
            nearby = creature_index.nearby(self.x, self.y, ATTACK_RADIUS) if creature_index else creature_list
            for other in nearby:
                if not other.is_prey_for(self):
                    continue
                if self.is_crocodile and not is_in_or_near_water(other.x, other.y):
                    continue
                if math.hypot(other.x - self.x, other.y - self.y) > ATTACK_RADIUS:
                    continue
                nutrition = min(PREY_ENERGY, other.energy)
                other.die('predation')
                if creature_index:
                    creature_index.remove(other)
                self.energy = min(MAX_ENERGY, self.energy + nutrition)
                self.last_food = now
                return True
        else:
            if self.energy >= MAX_ENERGY - FOOD_ENERGY:
                return False
            nearby_food = food_index.nearby(self.x, self.y, EAT_RADIUS) if food_index else food_list
            for food in nearby_food:
                if math.hypot(food['x'] - self.x, food['y'] - self.y) <= EAT_RADIUS:
                    food_list.remove(food)
                    if food_index:
                        food_index.remove(food)
                    self.energy = min(MAX_ENERGY, self.energy + FOOD_ENERGY)
                    self.last_food = now
                    return True
        return False

    def can_reproduce_with(self, other, now, population_counts=None):
        return (self is not other and self.species == other.species
                and self.ready_to_mate(now, population_counts)
                and other.ready_to_mate(now, population_counts)
                and math.hypot(self.x - other.x, self.y - other.y) <= REPRODUCTION_RADIUS)

    def reproduce(self, other, population_counts=None):
        now = sim_elapsed()
        if not self.can_reproduce_with(other, now, population_counts):
            return []

        cost = REPRODUCTION_COST_PRED if self.is_predator else REPRODUCTION_COST_HERB
        n = sample_litter_size()
        if self.is_predator:
            n = min(n, 2)
        affordable = int((min(self.energy, other.energy) - REPRODUCTION_RESERVE) // cost)
        n = min(n, affordable)
        self.energy -= cost * n
        other.energy -= cost * n
        self.last_reproduction = now
        other.last_reproduction = now
        self.reproduction_count += 1
        other.reproduction_count += 1

        children = [self._make_child(other) for _ in range(n)]
        for child in children:
            # Transfer energy from parents, including when species mutates.
            child.energy = 2 * cost
            _births[child.species] += 1
            if child.species == self.species:
                _lineage_births[child.species] += 1
        return children

    def _make_child(self, other):
        # Symmetric variation avoids compulsory metabolic growth each generation.
        avg_speed = (self.speed + other.speed) / 2
        child_speed = avg_speed * random.uniform(MUTATION_LOW, MUTATION_HIGH)
        child_speed = min(child_speed, MAX_SPEED)

        avg_dc = (self.direction_change + other.direction_change) / 2
        child_dc = avg_dc * random.uniform(1 - DIRECTION_CHANGE_MUTATION, 1 + DIRECTION_CHANGE_MUTATION)
        child_dc = max(0.1, min(0.3, child_dc))

        vision_parents = [p for p in (self, other) if p.vision_range > 0]
        if not vision_parents:
            if random.random() < VISION_CHANCE_NONE:
                child_vision = random.uniform(*VISION_RANGE_NONE)
                child_vangle = DEFAULT_VISION_ANGLE
            else:
                child_vision = 0
                child_vangle = 0
        elif len(vision_parents) == 1:
            parent = vision_parents[0]
            child_vision = parent.vision_range * random.uniform(MUTATION_LOW, MUTATION_HIGH)
            child_vangle = parent.vision_angle * random.uniform(MUTATION_LOW, MUTATION_HIGH)
        else:
            avg_vision = (self.vision_range + other.vision_range) / 2
            avg_vangle = (self.vision_angle + other.vision_angle) / 2
            child_vision = avg_vision * random.uniform(MUTATION_LOW, MUTATION_HIGH)
            child_vangle = avg_vangle * random.uniform(MUTATION_LOW, MUTATION_HIGH)

        if child_vision > 0:
            child_vision = min(child_vision, MAX_VISION_RANGE)
            child_vangle = max(MIN_VISION_ANGLE, min(MAX_VISION_ANGLE, child_vangle))

        # Child species:
        #  - both same predator → that predator
        #  - both herbivore → mutation roll (carn or croc or stay herb)
        #  - mixed species can't reproduce (filtered by can_reproduce_with)
        if self.species == other.species and self.species != SPECIES_HERB:
            child_species = self.species
        else:
            r = random.random()
            if r < CARNIVORE_CHANCE:
                child_species = SPECIES_CARN
            elif r < CARNIVORE_CHANCE + CROCODILE_CHANCE:
                child_species = SPECIES_CROC
            else:
                child_species = SPECIES_HERB

        return Creature(
            x=max(0, min(MAP_SIZE, (self.x + other.x) / 2 + random.uniform(-5, 5))),
            y=max(0, min(MAP_SIZE, (self.y + other.y) / 2 + random.uniform(-5, 5))),
            speed=child_speed,
            direction_change=child_dc,
            vision_range=child_vision,
            vision_angle=child_vangle,
            species=child_species,
        )


def initialize_simulation():
    """Reset the world. Live callers must hold _state_lock."""
    global creatures, foods, _events, _last_stats_time
    global _next_creature_id, _next_food_id, _simulation_tick, _simulation_id
    global simulation_extinct, _sent_food
    _events = []
    _history.clear()
    _deaths.clear()
    _births.clear()
    _lineage_births.clear()
    simulation_extinct = False
    _last_stats_time = 0.0
    _next_creature_id = 0
    _next_food_id = 0
    _sent_food = None
    _simulation_tick = 0
    _simulation_id += 1
    cx, cy = MAP_SIZE / 2, MAP_SIZE / 2
    creatures = []
    for _ in range(INITIAL_CREATURES):
        while True:
            x = cx + random.uniform(-INITIAL_CLUSTER_RADIUS, INITIAL_CLUSTER_RADIUS)
            y = cy + random.uniform(-INITIAL_CLUSTER_RADIUS, INITIAL_CLUSTER_RADIUS)
            if not is_water(x, y):
                break
        creatures.append(Creature(
            x=x, y=y,
            speed=random.uniform(*INITIAL_SPEED_RANGE),
            direction_change=random.uniform(0.1, 0.3),
            vision_range=0,
            species=SPECIES_HERB,
        ))
    foods = []
    while len(foods) < INITIAL_FOOD:
        spawn_food()
    maybe_log_stats(force=True)


def step_simulation():
    """Advance one fixed tick, without sleeping or accessing wall-clock time.

    Live callers hold _state_lock; offline experiments can call this directly.
    """
    global _simulation_tick, simulation_extinct, simulation_running
    if simulation_extinct:
        return
    _simulation_tick += 1
    now = sim_elapsed()

    # Age everyone before interactions so predation is independent of age order.
    for c in creatures:
        if not c.alive:
            continue
        if not c.is_adult and now - c.creation_time >= c.maturation_time():
            c.is_adult = True
        reached_old_age = (now - c.creation_time >= c.maturation_time() + ADULT_DURATION[c.species]
                           or (not c.is_predator and c.reproduction_count >= HERB_LITTER_LIMIT))
        if c.is_adult and not c.is_old and reached_old_age:
            c.is_old = True
            c.old_time = now
        if c.is_old and now - c.old_time >= c.old_age_duration():
            c.die('old_age')
        elif now - c.last_food > c.starvation_time() and c.is_hungry():
            c.die('starvation')

    food_index = FoodIndex(foods)
    creature_index = CreatureIndex(creatures)
    for c in creatures:
        if not c.alive:
            continue
        target = c.maybe_river_crossing(c.find_target(foods, creatures, food_index, creature_index))
        c.move(target)
        if creature_index:
            creature_index.update(c)
        c.try_eat(foods, creatures, food_index, creature_index)
        if c.energy <= 0:
            c.die('energy')
            if creature_index:
                creature_index.remove(c)

    # Each creature reproduces at most once per tick, regardless of list order.
    new_children = []
    paired = set()
    population_counts = Counter(c.species for c in creatures if c.alive)
    available = [c for c in creatures if c.ready_to_mate(now, population_counts)]
    available_ids = {c.id for c in available}
    for c in available:
        if c.id in paired:
            continue
        nearby = creature_index.nearby(c.x, c.y, REPRODUCTION_RADIUS) if creature_index else available
        for other in nearby:
            if other.id not in available_ids:
                continue
            if other is c or other.id in paired or other.species != c.species:
                continue
            if math.hypot(c.x - other.x, c.y - other.y) > REPRODUCTION_RADIUS:
                continue
            children = c.reproduce(other, population_counts)
            if children:
                new_children.extend(children)
                paired.update((c.id, other.id))
                break
    creatures.extend(new_children)
    creatures[:] = [c for c in creatures if c.alive]
    if not creatures:
        simulation_extinct = True
        simulation_running = False
        maybe_log_stats(force=True)
    else:
        for _ in range(FOOD_GROWTH_ATTEMPTS):
            spawn_food()
        maybe_log_stats()


def broadcast_state():
    """Broadcast atomically with mutations and consume only broadcast events.

    Plants never move, so pages that already have them get only the changes.
    """
    global _sent_food
    state = current_state()
    food = {f['id']: f for f in state['food']}
    # Until this broadcast is out, assume it fails: the next one is then complete.
    previous, _sent_food = _sent_food, None
    if previous is not None:
        del state['food']
        state['foodAdded'] = [f for food_id, f in food.items() if food_id not in previous]
        state['foodRemoved'] = [food_id for food_id in previous if food_id not in food]
    if _visitors:
        # Only pages that have the complete state from handle_connect.
        socketio.emit('simulation_state', state, to=list(_visitors))
    _sent_food = food
    _events.clear()


def is_connected(sid):
    """Whether a page is still there; includes the ping timeout.

    Handling 'disconnect' instead is not enough: if a page leaves while it
    connects, that event can come before 'connect' ends, or not at all, and
    the page would keep the world running forever.
    """
    try:
        return socketio.server.get_environ(sid) is not None
    except KeyError:  # the last page is leaving right now
        return False


def update_simulation():
    """Run the world while somebody watches; handle_connect starts it again.

    The world has its own clock (ticks), so time without visitors does not
    exist for it: it continues exactly where it stopped.
    """
    global _simulation_task
    logger.info('World %d runs from %s s', _simulation_id, sim_elapsed())
    failures = 0
    last_watched = time.monotonic()
    while True:
        started = time.monotonic()
        with _state_lock:
            _visitors.difference_update([sid for sid in _visitors if not is_connected(sid)])
            if _visitors:
                last_watched = started
            elif started - last_watched >= EMPTY_GRACE:
                logger.info('Nobody watches, world %d stops at %s s', _simulation_id, sim_elapsed())
                _simulation_task = None
                return
            if simulation_running:
                # This is the only simulation thread: an error must not end it,
                # or the world would stay frozen until the process restarts.
                try:
                    if failures and failures % MAX_FAILED_TICKS == 0:
                        logger.error('%d ticks in a row failed, starting a new world', failures)
                        initialize_simulation()
                    step_simulation()
                    failures = 0
                except Exception:
                    failures += 1
                    if failures % MAX_FAILED_TICKS == 1:
                        logger.exception('Error in simulation tick %d', _simulation_tick)
                # Rendering interpolates between snapshots; ecology still runs
                # every 0.1 s. Terminal states must reach clients immediately.
                if _simulation_tick % SNAPSHOT_INTERVAL_TICKS == 0 or simulation_extinct:
                    try:
                        broadcast_state()
                    except Exception:
                        logger.exception('Error sending state')
        socketio.sleep(max(0, TICK_SECONDS - (time.monotonic() - started)))


@app.context_processor
def inject_asset_version():
    static_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')

    def asset_version(filename):
        try:
            return int(os.path.getmtime(os.path.join(static_dir, filename)))
        except OSError:
            return 0
    return {'asset_version': asset_version}


@app.route('/')
def index():
    return render_template('index.html')


def current_state(include_history=False):
    return {
        'simulationId': f'{_process_id}:{_simulation_id}',
        'extinct': simulation_extinct,
        'creatures': [{
            'id': c.id,
            'x': round(c.x, 2), 'y': round(c.y, 2), 'direction': round(c.direction, 4),
            'species': c.species,
            'vision': round(c.effective_vision_range(), 2), 'visionAngle': round(c.vision_angle, 4),
            'speed': round(c.effective_speed(), 3), 'isAdult': c.is_adult, 'isOld': c.is_old,
        } for c in creatures],
        'food': [{'id': food['id'], 'x': round(food['x'], 2), 'y': round(food['y'], 2)} for food in foods],
        'simulationTime': sim_elapsed(),
        'events': list(_history if include_history else _events),
    }


@socketio.on('connect')
def handle_connect():
    global simulation_running, _simulation_task
    logger.info('Client connected')
    with _state_lock:
        if _simulation_id == 0:
            initialize_simulation()
            simulation_running = True
        state = current_state(include_history=True)
        if _sent_food is not None:
            state['food'] = list(_sent_food.values())  # the next broadcast builds on these
        socketio.emit('simulation_state', state, to=request.sid)
        _visitors.add(request.sid)
        if _simulation_task is None:
            _simulation_task = socketio.start_background_task(update_simulation)


@socketio.on('init_simulation')
def handle_init():
    """Restart the shared world. Any visitor may ask, so one limit covers all."""
    global simulation_running, _last_restart
    with _state_lock:
        now = time.monotonic()
        wait = 0 if _last_restart is None else _last_restart + RESTART_COOLDOWN - now
        # Nobody loses anything when an extinct world is replaced.
        if wait > 0 and not simulation_extinct:
            socketio.emit('restart_refused', {'retryAfter': math.ceil(wait)}, to=request.sid)
            return
        logger.info('Re-initializing simulation')
        initialize_simulation()
        _last_restart = now
        simulation_running = True
        broadcast_state()


if __name__ == '__main__':
    socketio.run(app, debug=False, host='0.0.0.0', allow_unsafe_werkzeug=True)
