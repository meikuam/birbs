
import board

from adafruit_motor import servo
from adafruit_pca9685 import PCA9685

from src.utils.common import Singleton
from src.hardware.common import Valve, ActionServo
from src.hardware.water_sensor import WaterLevel, WaterSensor
from src.hardware.drinker import Drinker
from src.hardware.feeder import Feeder


class Birbs(metaclass=Singleton):
    def __init__(self):
        self.i2c = board.I2C()
        self.water_level = WaterLevel(self.i2c)
        self.pca = PCA9685(self.i2c)
        self.pca.frequency = 50

        self.servo0 = servo.Servo(self.pca.channels[0], min_pulse=500, max_pulse=2500)  # пеки подача воды открыто 60 закрыто 145
        self.servo1 = servo.Servo(self.pca.channels[1], min_pulse=500, max_pulse=2500)  # попуги подача воды открыто 65 закрыто 145

        self.servo2 = servo.Servo(self.pca.channels[2], min_pulse=500, max_pulse=2500)  # пеки слив 50 закрыто 130
        self.servo3 = servo.Servo(self.pca.channels[3], min_pulse=500, max_pulse=2500)  # попуги слив воды открыто 50 закрыто 140
        

        self.servo8 = servo.Servo(self.pca.channels[8], min_pulse=500, max_pulse=2500)  # попуги подача корма 90 закрыто 60 открыто
        self.servo9 = servo.Servo(self.pca.channels[9], min_pulse=500, max_pulse=2500)  # попуги сброс корма 95 закрыто 170 открыто

        self.servo10 = servo.Servo(self.pca.channels[10], min_pulse=500, max_pulse=2500)  # пеки подача корма 90 закрыто 125 открыто
        self.servo11 = servo.Servo(self.pca.channels[11], min_pulse=500, max_pulse=2500)  # пеки сброс корма 100 закрыто 30 открыто


        self.pek_in_valve = Valve(self.servo0, 60, 145)
        self.pek_out_valve = Valve(self.servo2, 50, 120)
        self.pek_water_sensor = WaterSensor(self.water_level, 1, 80, 65)
        self.pek_drinker = Drinker(self.pek_in_valve, self.pek_out_valve, self.pek_water_sensor, action_timeout=15)

        self.pop_in_valve = Valve(self.servo1, 60, 145)
        self.pop_out_valve = Valve(self.servo3, 50, 130)
        self.pop_water_sensor = WaterSensor(self.water_level, 0, 80, 70)
        self.pop_drinker = Drinker(self.pop_in_valve, self.pop_out_valve, self.pop_water_sensor, action_timeout=15)

        self.pop_feed = ActionServo(self.servo8, 125, 90, 0.35)
        self.pop_box = ActionServo(self.servo9, 170, 95, 2)
        self.pop_feeder = Feeder(self.pop_box, self.pop_feed)

        self.pek_feed = ActionServo(self.servo10, 125, 90, 0.40)
        self.pek_box = ActionServo(self.servo11, 30, 100, 2)
        self.pek_feeder = Feeder(self.pek_box, self.pek_feed)

    def __del__(self):
        self.i2c.deinit()
