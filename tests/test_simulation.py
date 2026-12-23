import math
import random
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

import simple_websocket

import server as sim


class SimulationTests(unittest.TestCase):
    def setUp(self):
        random.seed(42)
        sim.initialize_simulation()
        sim.creatures = []
        sim.foods = []
        sim._simulation_tick = 100
        sim.simulation_running = False

    def creature(self, species=sim.SPECIES_HERB, x=100, y=100, **traits):
        c = sim.Creature(x, y, species=species, **traits)
        c.is_adult = True
        c.last_food = 0
        sim.creatures.append(c)
        return c

    def test_initial_food_is_on_land(self):
        sim.initialize_simulation()
        self.assertEqual(len(sim.foods), sim.INITIAL_FOOD)
        self.assertFalse(any(sim.is_water(f['x'], f['y']) for f in sim.foods))
        self.assertFalse(any(sim.is_water(c.x, c.y) for c in sim.creatures))
        self.assertEqual(sim.current_state()['events'][0]['t'], 0)

    def test_food_index_matches_full_scan_over_seeded_run(self):
        def snapshot():
            random.seed(17)
            sim.initialize_simulation()
            for c in sim.creatures:
                c.vision_range = 60
                c.vision_angle = math.pi / 2
            for _ in range(200):
                sim.step_simulation()
            state = sim.current_state()
            state.pop('simulationId')
            return state, random.getstate()

        indexed = snapshot()
        with patch.object(sim, 'FoodIndex', return_value=None), patch.object(sim, 'CreatureIndex', return_value=None):
            scanned = snapshot()
        self.assertEqual(indexed, scanned)

    def test_creature_index_tracks_movement_and_death(self):
        a, b = self.creature(x=50), self.creature(x=900)
        index = sim.CreatureIndex(sim.creatures)
        self.assertEqual(index.nearby(50, 100, 1), [a])
        a.x = 900
        index.update(a)
        self.assertEqual(index.nearby(50, 100, 1), [])
        self.assertEqual(index.nearby(900, 100, 1), [a, b])
        a.die('energy')
        index.remove(a)
        index.remove(a)
        self.assertEqual(index.counts[sim.SPECIES_HERB], 1)
        self.assertEqual(index.nearby(900, 100, 1), [b])

    def test_food_index_handles_cell_edges_and_consumption(self):
        foods = [{'x': 50, 'y': 50}, {'x': 49, 'y': 49}, {'x': 1000, 'y': 1000}]
        index = sim.FoodIndex(foods)
        self.assertEqual(index.nearby(50, 50, 2), foods[:2])
        index.remove(foods[0])
        self.assertEqual(index.nearby(50, 50, 2), foods[1:2])
        self.assertEqual(index.nearby(1000, 1000, 0), foods[2:])

    def test_movement_stops_at_target_and_charges_actual_distance(self):
        c = self.creature(speed=25)
        c.move((101, 100))
        self.assertEqual((c.x, c.y), (101, 100))
        expected = 100 - (sim.MOVEMENT_COST + sim.SPEED_COST * 25 + sim.DIRECTION_CHANGE_COST * c.direction_change) * sim.SPECIES_METABOLISM[c.species]
        self.assertAlmostEqual(c.energy, expected)

    def test_newborn_stays_inside_map(self):
        a = self.creature(x=0, y=sim.MAP_SIZE)
        b = self.creature(x=0, y=sim.MAP_SIZE)
        for _ in range(50):
            child = a._make_child(b)
            self.assertTrue(0 <= child.x <= sim.MAP_SIZE)
            self.assertTrue(0 <= child.y <= sim.MAP_SIZE)

    def test_self_and_dead_partner_cannot_reproduce(self):
        a, b = self.creature(), self.creature()
        self.assertEqual(a.reproduce(a), [])
        b.die('energy')
        self.assertEqual(a.reproduce(b), [])
        self.assertEqual(b.reproduce(a), [])

    def test_old_predators_reproduce_regardless_of_list_order(self):
        for species in (sim.SPECIES_CARN, sim.SPECIES_CROC):
            with self.subTest(species=species):
                sim.creatures = []
                for _ in range(20):
                    self.creature(x=900, y=900)
                a = self.creature(species, y=sim.river_center_y(100))
                b = self.creature(species, y=sim.river_center_y(100))
                for c in (a, b):
                    c.is_old = True
                    c.old_time = sim.sim_elapsed()
                    c.last_food = sim.sim_elapsed()
                sim.step_simulation()
                self.assertEqual(a.reproduction_count, 1)
                self.assertEqual(b.reproduction_count, 1)
                self.assertGreater(len(sim.creatures), 2)

    def test_old_herbivores_are_not_fertile(self):
        a, b = self.creature(), self.creature()
        a.is_old = True
        self.assertFalse(a.can_mate())
        self.assertEqual(a.reproduce(b), [])

    def test_reproduction_transfers_energy_and_keeps_parent_reserve(self):
        for _ in range(20):
            self.creature(x=900, y=900)
        for species in (sim.SPECIES_HERB, sim.SPECIES_CARN, sim.SPECIES_CROC):
            with self.subTest(species=species):
                a, b = self.creature(species), self.creature(species)
                total_before = a.energy + b.energy
                with patch.object(sim, 'sample_litter_size', return_value=4):
                    children = a.reproduce(b)
                self.assertGreater(len(children), 0)
                self.assertAlmostEqual(total_before, a.energy + b.energy + sum(c.energy for c in children))
                self.assertGreaterEqual(a.energy, sim.REPRODUCTION_RESERVE)
                self.assertGreaterEqual(b.energy, sim.REPRODUCTION_RESERVE)
                self.assertEqual(a.reproduce(b), [])

    def test_low_energy_parent_does_not_reproduce(self):
        a, b = self.creature(), self.creature()
        a.energy = sim.REPRODUCTION_COST_HERB + sim.REPRODUCTION_RESERVE - 1
        self.assertEqual(a.reproduce(b), [])
        self.assertEqual(a.reproduction_count, 0)

    def test_predator_mutation_inherits_only_energy_paid_by_parents(self):
        a, b = self.creature(), self.creature()
        with patch.object(sim.random, 'random', return_value=0):
            children = a.reproduce(b)
        self.assertTrue(all(c.is_carnivore for c in children))
        self.assertTrue(all(c.energy == 2 * sim.REPRODUCTION_COST_HERB for c in children))
        self.assertAlmostEqual(a.energy + b.energy + sum(c.energy for c in children), 200)

    def test_predator_cannot_gain_more_energy_than_prey_contains(self):
        predator = self.creature(sim.SPECIES_CARN)
        prey = self.creature()
        predator.energy = 40
        prey.energy = 12
        self.assertTrue(predator.try_eat([], sim.creatures))
        self.assertEqual(predator.energy, 52)

    def test_visible_juvenile_predator_is_still_a_threat(self):
        prey = self.creature(vision_range=50, vision_angle=math.pi)
        predator = self.creature(sim.SPECIES_CARN, x=105)
        predator.is_adult = False
        self.assertIs(prey._scan_predator(sim.creatures), predator)

    def test_food_caps_energy_and_full_herb_leaves_food(self):
        c = self.creature()
        c.energy = sim.MAX_ENERGY
        sim.foods = [{'x': c.x, 'y': c.y}]
        self.assertFalse(c.try_eat(sim.foods, sim.creatures))
        c.energy = sim.MAX_ENERGY - sim.FOOD_ENERGY - 1
        self.assertTrue(c.try_eat(sim.foods, sim.creatures))
        self.assertLessEqual(c.energy, sim.MAX_ENERGY)

    def test_no_energy_creature_dies(self):
        c = self.creature()
        c.last_food = sim.sim_elapsed()
        c.energy = 0
        sim.step_simulation()
        self.assertFalse(c.alive)
        self.assertEqual(c.death_reason, 'energy')
        self.assertNotIn(c, sim.creatures)

    def test_full_energy_reserve_prevents_false_starvation(self):
        c = self.creature()
        c.last_food = sim.sim_elapsed() - c.starvation_time() - 1
        sim.step_simulation()
        self.assertTrue(c.alive)

    def test_hungry_creature_does_not_follow_rescue_herd(self):
        c = self.creature()
        self.creature(x=200)
        c.energy = sim.HUNGRY_ENERGY - 1
        self.assertIsNone(c.find_target([], sim.creatures))

    def test_rescue_herd_does_not_seek_infertile_partner(self):
        c = self.creature()
        other = self.creature(x=200)
        other.is_old = True
        self.assertIsNone(c.find_target([], sim.creatures))

    def test_young_creature_does_not_flee_harmless_predator(self):
        c = self.creature(vision_range=50, vision_angle=math.pi)
        c.is_adult = False
        self.creature(sim.SPECIES_CARN, x=105)
        self.assertIsNone(c._scan_predator(sim.creatures))

    def test_croc_cannot_attack_prey_outside_hunting_band(self):
        x = 100
        edge = sim.river_center_y(x) + sim.RIVER_HALF_WIDTH + sim.CROC_HUNT_LAND_RANGE
        c = self.creature(sim.SPECIES_CROC, x=x, y=edge - 1)
        prey = self.creature(x=x, y=edge + 1)
        c.energy = 40
        self.assertFalse(c.try_eat([], sim.creatures))
        self.assertTrue(prey.alive)

    def test_children_cannot_be_eaten_and_death_is_counted_once(self):
        predator = self.creature(sim.SPECIES_CARN)
        prey = self.creature()
        predator.energy = 40
        prey.is_adult = False
        self.assertFalse(predator.try_eat([], sim.creatures))
        prey.is_adult = True
        self.assertTrue(predator.try_eat([], sim.creatures))
        prey.die('energy')
        self.assertEqual(sim._deaths['predation'], 1)
        self.assertEqual(sim._deaths['energy'], 0)

    def test_snapshot_does_not_drain_events_or_alias_food(self):
        sim.foods = [{'id': 1, 'x': 1, 'y': 2}]
        first = sim.current_state()
        second = sim.current_state()
        self.assertEqual(first['events'], second['events'])
        first['food'][0]['x'] = 9
        self.assertEqual(sim.foods[0]['x'], 1)

    def test_fixed_clock_ignores_wall_time(self):
        c = self.creature()
        c.is_adult = False
        before = sim.sim_elapsed()
        with patch.object(sim.time, 'time', return_value=10**12):
            sim.step_simulation()
        self.assertAlmostEqual(sim.sim_elapsed() - before, sim.TICK_SECONDS)
        self.assertFalse(c.is_adult)

    def test_extinction_freezes_time_food_and_history(self):
        c = self.creature()
        c.energy = 0
        c.last_food = sim.sim_elapsed()
        sim.simulation_running = True
        sim.step_simulation()
        self.assertTrue(sim.simulation_extinct)
        self.assertFalse(sim.simulation_running)
        self.assertTrue(sim._history[-1]['empty'])
        terminal = sim.current_state(include_history=True)
        for _ in range(200):
            sim.step_simulation()
        self.assertEqual(terminal, sim.current_state(include_history=True))
        self.assertEqual(sum(bool(e.get('empty')) for e in sim._history), 1)

    def test_predator_detects_prey_without_inherited_sight(self):
        carn = self.creature(sim.SPECIES_CARN)
        prey = self.creature(x=220)
        carn.energy = 40
        self.assertEqual(carn.find_target([], sim.creatures), (prey.x, prey.y))

    def test_sated_crocodile_waits_in_water(self):
        croc = self.creature(sim.SPECIES_CROC, y=sim.river_center_y(100))
        self.assertEqual(croc.find_target([], sim.creatures), (croc.x, croc.y))

    def test_predators_do_not_age_after_two_litters(self):
        carn = self.creature(sim.SPECIES_CARN)
        carn.reproduction_count = 2
        sim.step_simulation()
        self.assertFalse(carn.is_old)
        carn.creation_time = sim.sim_elapsed() - sim.ADULT_DURATION[carn.species] - carn.maturation_time()
        sim.step_simulation()
        self.assertTrue(carn.is_old)

    def test_lonely_herbivore_ages_without_offspring(self):
        herb = self.creature()
        herb.creation_time = sim.sim_elapsed() - sim.ADULT_DURATION[herb.species] - herb.maturation_time()
        sim.step_simulation()
        self.assertEqual(herb.reproduction_count, 0)
        self.assertTrue(herb.is_old)

    def test_predator_reproduction_requires_prey(self):
        a, b = self.creature(sim.SPECIES_CARN), self.creature(sim.SPECIES_CARN)
        self.assertFalse(a.can_reproduce_with(b, sim.sim_elapsed()))
        self.assertEqual(a._scan_mate(sim.creatures), (None, float('inf')))
        for _ in range(12):
            self.creature(x=900, y=900)
        self.assertTrue(a.can_reproduce_with(b, sim.sim_elapsed()))

    def test_paused_loop_does_not_age_creatures(self):
        self.creature()
        before = sim.current_state()
        with patch.object(sim.socketio, 'sleep', side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                sim.update_simulation()
        self.assertEqual(before, sim.current_state())

    def test_wire_rounding_does_not_change_world_or_random_state(self):
        c = self.creature(x=123.456789, y=234.567891)
        sim.foods = [{'id': 1, 'x': 22.123456, 'y': 44.654321}]
        before = (c.__dict__.copy(), sim.foods[0].copy(), random.getstate())
        for _ in range(10):
            wire = sim.current_state()
        self.assertEqual(wire['creatures'][0]['x'], 123.46)
        self.assertEqual(wire['food'][0]['x'], 22.12)
        self.assertEqual(before, (c.__dict__, sim.foods[0], random.getstate()))

    def test_broadcast_decimation_preserves_simulation_ticks(self):
        self.creature()
        sim.simulation_running = True
        start_tick = sim._simulation_tick
        emitted_times = []
        with patch.object(sim.socketio, 'sleep', side_effect=[None, None, None, InterruptedError]), \
             patch.object(sim, 'broadcast_state', side_effect=lambda: emitted_times.append(sim.sim_elapsed())):
            with self.assertRaises(InterruptedError):
                sim.update_simulation()
        self.assertEqual(sim._simulation_tick, start_tick + 4)
        self.assertEqual(emitted_times, [(start_tick + 2) / 10, (start_tick + 4) / 10])

    def test_extinction_broadcast_is_immediate_between_regular_snapshots(self):
        self.creature().energy = 0
        sim.simulation_running = True
        with patch.object(sim.socketio, 'sleep', side_effect=InterruptedError), \
             patch.object(sim, 'broadcast_state') as broadcast:
            with self.assertRaises(InterruptedError):
                sim.update_simulation()
        self.assertTrue(sim.simulation_extinct)
        self.assertEqual(sim._simulation_tick % 2, 1)
        broadcast.assert_called_once()

    def test_failed_tick_does_not_end_the_simulation_loop(self):
        self.creature()
        sim.simulation_running = True
        start_tick = sim._simulation_tick
        world = sim._simulation_id
        spawn_food = sim.spawn_food
        with patch.object(sim.socketio, 'sleep', side_effect=[None, None, InterruptedError]), \
             patch.object(sim, 'broadcast_state'), \
             patch.object(sim, 'spawn_food', side_effect=[RuntimeError('boom')] + [spawn_food] * 10), \
             self.assertLogs(sim.logger, 'ERROR') as logs:
            with self.assertRaises(InterruptedError):
                sim.update_simulation()
        self.assertEqual(sim._simulation_tick, start_tick + 3)
        self.assertEqual(sim._simulation_id, world)
        self.assertEqual(len(logs.output), 1)
        self.assertIn('boom', logs.output[0])

    def test_world_that_keeps_failing_is_replaced_without_flooding_the_log(self):
        self.creature()
        sim.simulation_running = True
        world = sim._simulation_id
        step = sim.step_simulation

        def broken_world_only():
            if sim._simulation_id == world:
                raise RuntimeError('boom')
            step()

        ticks = sim.MAX_FAILED_TICKS + 2
        with patch.object(sim.socketio, 'sleep', side_effect=[None] * (ticks - 1) + [InterruptedError]), \
             patch.object(sim, 'broadcast_state'), \
             patch.object(sim, 'step_simulation', side_effect=broken_world_only), \
             self.assertLogs(sim.logger, 'ERROR') as logs:
            with self.assertRaises(InterruptedError):
                sim.update_simulation()
        self.assertEqual(sim._simulation_id, world + 1)
        self.assertEqual(sim._simulation_tick, 2)
        self.assertTrue(sim.simulation_running)
        self.assertEqual(len(logs.output), 2)


class ConnectionTests(unittest.TestCase):
    def setUp(self):
        sim._visitors.clear()
        sim._simulation_id = 0
        sim._simulation_task = None
        sim._last_restart = None
        sim.simulation_running = False
        self.background = patch.object(sim.socketio, 'start_background_task', return_value=object())
        self.background_mock = self.background.start()
        self.addCleanup(self.background.stop)

    def connect(self):
        client = sim.socketio.test_client(sim.app)
        self.addCleanup(client.disconnect)
        return client

    def test_connect_does_not_reset_world_or_broadcast_to_others(self):
        a = self.connect()
        a.get_received()
        sim.step_simulation()
        sim._events.clear()
        before = sim.current_state()
        b = self.connect()
        self.assertEqual(before, sim.current_state())
        self.assertEqual(a.get_received(), [])
        self.assertEqual(b.get_received()[0]['args'][0]['simulationTime'], sim.TICK_SECONDS)
        self.background_mock.assert_called_once()

    def test_restart_reaches_every_client_and_resets_clock(self):
        a, b = self.connect(), self.connect()
        a.get_received()
        b.get_received()
        sim.step_simulation()
        old_id = sim.current_state()['simulationId']
        a.emit('init_simulation')
        for client in (a, b):
            state = client.get_received()[0]['args'][0]
            self.assertNotEqual(state['simulationId'], old_id)
            self.assertEqual(state['simulationTime'], 0)
            self.assertEqual(state['events'][0]['t'], 0)
        self.assertEqual(sim._events, [])

    def test_connect_keeps_paused_world_paused(self):
        self.connect()
        sim.simulation_running = False
        self.connect()
        self.assertFalse(sim.simulation_running)

    def test_visitors_cannot_stop_or_start_the_world(self):
        a = self.connect()
        a.emit('stop_simulation')
        self.assertTrue(sim.simulation_running)
        sim.simulation_running = False
        a.emit('start_simulation')
        self.assertFalse(sim.simulation_running)

    def test_restart_limit_is_shared_by_all_visitors(self):
        a, b = self.connect(), self.connect()
        with patch.object(sim.time, 'monotonic', return_value=1000.0) as clock:
            a.emit('init_simulation')
            world = sim._simulation_id
            a.get_received()
            b.get_received()
            clock.return_value = 1000.5
            b.emit('init_simulation')
            self.assertEqual(sim._simulation_id, world)
            self.assertEqual(a.get_received(), [])
            refusal, = b.get_received()
            self.assertEqual(refusal['name'], 'restart_refused')
            self.assertEqual(refusal['args'], [{'retryAfter': sim.RESTART_COOLDOWN}])
            clock.return_value = 1000.0 + sim.RESTART_COOLDOWN
            b.emit('init_simulation')
            self.assertEqual(sim._simulation_id, world + 1)

    def test_extinct_world_can_be_restarted_despite_the_limit(self):
        a = self.connect()
        a.emit('init_simulation')
        world = sim._simulation_id
        sim.creatures = []
        sim.step_simulation()
        a.emit('init_simulation')
        self.assertEqual(sim._simulation_id, world + 1)
        self.assertFalse(sim.simulation_extinct)

    def test_reconnect_does_not_revive_extinct_world(self):
        a = self.connect()
        sim.creatures = []
        sim.step_simulation()
        end_time = sim.sim_elapsed()
        b = self.connect()
        self.assertTrue(b.get_received()[0]['args'][0]['extinct'])
        self.assertFalse(sim.simulation_running)
        self.assertEqual(sim.sim_elapsed(), end_time)
        a.emit('init_simulation')
        self.assertFalse(sim.simulation_extinct)
        self.assertTrue(sim.simulation_running)
        self.assertEqual(len(sim.creatures), sim.INITIAL_CREATURES)

    def test_homepage_renders(self):
        response = sim.app.test_client().get('/')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'simulationCanvas', response.data)

    def test_a_new_server_process_cannot_reuse_the_browser_world_id(self):
        self.connect()
        other_id = subprocess.check_output(
            [sys.executable, '-c', 'import server; server.initialize_simulation(); print(server.current_state()["simulationId"])'],
            cwd=Path(__file__).resolve().parents[1], text=True,
        ).strip()
        self.assertNotEqual(sim.current_state()['simulationId'], other_id)


class TimeUp(Exception):
    pass


class VisitorTests(unittest.TestCase):
    """The real simulation loop with real connections, on a fake wall clock."""

    def setUp(self):
        self.now = 1000.0
        self.reset()
        self.threads = 0
        for target, name, replacement in ((sim.time, 'monotonic', lambda: self.now),
                                          (sim.socketio, 'start_background_task', self.start_thread)):
            patcher = patch.object(target, name, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

    def reset(self):
        random.seed(5)
        sim._visitors.clear()
        sim._simulation_id = 0
        sim._simulation_task = None
        sim._last_restart = None
        sim.simulation_running = False

    def start_thread(self, target):
        self.assertIs(target, sim.update_simulation)
        self.threads += 1
        return object()

    def connect(self):
        client = sim.socketio.test_client(sim.app)
        self.addCleanup(lambda: client.is_connected() and client.disconnect())
        return client

    def run_world(self, seconds, actions=None):
        """Run the simulation thread until it ends by itself, or for this long.

        actions maps seconds from now to what the visitors do then.
        """
        start = self.now
        actions = sorted((actions or {}).items())

        def sleep(delay):
            self.now += delay
            while actions and self.now - start >= actions[0][0] - 1e-6:
                actions.pop(0)[1]()
            if self.now - start >= seconds - 1e-6:
                raise TimeUp

        self.assertIsNotNone(sim._simulation_task)
        with patch.object(sim.socketio, 'sleep', sleep):
            try:
                sim.update_simulation()
            except TimeUp:
                pass
        return self.now - start

    @staticmethod
    def world():
        return ([vars(c).copy() for c in sim.creatures], [f.copy() for f in sim.foods], random.getstate(),
                sim._simulation_tick, sim._deaths.copy(), sim._births.copy(), list(sim._history))

    def test_a_year_without_visitors_leaves_no_trace_in_the_world(self):
        self.connect()
        self.run_world(75)
        uninterrupted = self.world()

        self.reset()
        a = self.connect()
        ran = self.run_world(1000, {25: a.disconnect})
        self.assertAlmostEqual(ran, 25 + sim.EMPTY_GRACE)
        self.assertIsNone(sim._simulation_task)
        stopped = self.world()
        # Children, adults and old animals: every kind of clock is running.
        self.assertEqual({(c.is_adult, c.is_old) for c in sim.creatures}, {(False, False), (True, False), (True, True)})
        self.now += 365 * 24 * 3600
        b = self.connect()
        self.assertEqual(stopped, self.world())
        state = b.get_received()[0]['args'][0]
        self.assertEqual(state['simulationTime'], 25 + sim.EMPTY_GRACE)
        self.assertEqual(state['events'], stopped[-1])
        self.run_world(75 - (25 + sim.EMPTY_GRACE))
        self.assertEqual(uninterrupted, self.world())

    def test_visitor_returning_in_time_does_not_stop_the_world(self):
        a = self.connect()
        self.run_world(50, {5: a.disconnect, 5 + sim.EMPTY_GRACE - 1: self.connect})
        self.assertAlmostEqual(sim.sim_elapsed(), 50)
        self.assertEqual(self.threads, 1)

    def test_world_runs_until_the_last_visitor_leaves(self):
        a, b, c = self.connect(), self.connect(), self.connect()
        ran = self.run_world(1000, {1: a.disconnect, 2: c.disconnect, 40: b.disconnect})
        self.assertAlmostEqual(ran, 40 + sim.EMPTY_GRACE)
        self.assertEqual(self.threads, 1)
        self.connect()
        self.connect()
        self.assertEqual(self.threads, 2)

    def test_nothing_is_computed_before_the_first_visitor(self):
        self.assertEqual(sim.app.test_client().get('/').status_code, 200)
        self.assertEqual((self.threads, sim._simulation_id), (0, 0))

    def test_restart_and_extinction_work_after_a_pause(self):
        a = self.connect()
        self.run_world(1000, {5: a.disconnect})
        a = self.connect()
        a.emit('init_simulation')
        self.assertEqual(a.get_received()[-1]['args'][0]['simulationTime'], 0)
        self.run_world(10)
        self.assertAlmostEqual(sim.sim_elapsed(), 10)
        for c in sim.creatures:
            c.die('energy')
        ran = self.run_world(1000, {50: a.disconnect})
        self.assertAlmostEqual(ran, 50 + sim.EMPTY_GRACE)
        b = self.connect()
        self.assertTrue(b.get_received()[0]['args'][0]['extinct'])
        b.emit('init_simulation')
        self.run_world(10)
        self.assertAlmostEqual(sim.sim_elapsed(), 10)

    def test_visitor_who_leaves_while_connecting_is_not_counted(self):
        # Another connection creates the namespace, so that the new one can be found.
        a = self.connect()
        manager = sim.socketio.server.manager
        known = dict(manager.get_participants('/', None))
        with sim._state_lock:  # the simulation is in the middle of a tick
            connecting = threading.Thread(target=self.connect)
            connecting.start()
            new = {}
            while not new:
                new = {sid: eio for sid, eio in list(manager.get_participants('/', None)) if sid not in known}
                time.sleep(.01)
            time.sleep(.1)
            (sid, eio_sid), = new.items()
            sim.socketio.server._handle_eio_disconnect(eio_sid, 'transport close')
        connecting.join()
        self.assertNotIn(sid, sim._visitors)
        self.assertEqual(len(sim._visitors), 1)
        a.disconnect()
        self.assertEqual(sim._visitors, set())

    def test_every_page_can_follow_the_plants(self):
        pages = {}

        def follow(client):
            """Keep the plants the way static/simulation.js does."""
            for message in client.get_received():
                state = message['args'][0]
                if 'food' in state:
                    pages[client] = {f['id']: f for f in state['food']}
                else:
                    for food_id in state['foodRemoved']:
                        del pages[client][food_id]
                    for f in state['foodAdded']:
                        self.assertFalse(f['id'] in pages[client])
                        pages[client][f['id']] = f
                    sizes.append(len(state['foodAdded']) + len(state['foodRemoved']))

        def check():
            for client in clients:
                follow(client)
                self.assertEqual(list(pages[client].values()), sim.current_state()['food'])

        def failing(*args, **kwargs):
            raise RuntimeError('boom')

        def fail_once():
            with patch.object(sim.socketio, 'emit', failing), self.assertLogs(sim.logger, 'ERROR'):
                for _ in range(2):
                    sim.step_simulation()
                try:
                    sim.broadcast_state()
                except RuntimeError:
                    sim.logger.exception('Error sending state')

        sizes = []
        clients = [self.connect()]
        late = {round(t, 1): lambda: clients.append(self.connect()) for t in (3.1, 7.2, 20.3, 31.5)}
        self.run_world(40, late)
        check()
        self.run_world(1, {.5: fail_once})
        check()
        self.assertGreater(len(sizes), 500)
        self.assertLess(sum(sizes) / len(sizes), 5)
        clients[1].emit('init_simulation')
        check()
        self.run_world(20)
        check()

    def test_snapshot_carries_only_what_the_page_reads(self):
        a = self.connect()
        self.run_world(1)
        first, *_, last = [m['args'][0] for m in a.get_received()]
        self.assertEqual(set(last['creatures'][0]), {
            'id', 'x', 'y', 'direction', 'species', 'vision', 'visionAngle', 'speed', 'isAdult', 'isOld'})
        self.assertIn('food', first)
        self.assertNotIn('food', last)


class VanishedVisitorTests(unittest.TestCase):
    def test_world_stops_when_a_silent_visitor_misses_the_pings(self):
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            port = s.getsockname()[1]
        code = f"""
import server
server.EMPTY_GRACE = .5
server.socketio.server.eio.ping_interval = server.socketio.server.eio.ping_timeout = .5
server.socketio.run(server.app, host='127.0.0.1', port={port}, allow_unsafe_werkzeug=True)
"""
        process = subprocess.Popen([sys.executable, '-c', code], cwd=Path(__file__).resolve().parents[1],
                                   stderr=subprocess.PIPE, text=True)
        self.addCleanup(process.stderr.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        stopped = threading.Event()

        def read():
            for line in process.stderr:
                if 'Nobody watches' in line:
                    stopped.set()

        threading.Thread(target=read, daemon=True).start()
        for attempt in range(100):
            try:
                visitor = simple_websocket.Client(f'ws://127.0.0.1:{port}/socket.io/?EIO=4&transport=websocket')
                break
            except ConnectionRefusedError:
                time.sleep(.1)
        visitor.receive(timeout=5)
        visitor.send('40')  # joins, but never answers a ping
        while 'simulation_state' not in (visitor.receive(timeout=5) or 'simulation_state'):
            pass
        self.assertTrue(stopped.wait(20))


if __name__ == '__main__':
    unittest.main()
