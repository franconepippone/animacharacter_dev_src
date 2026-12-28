from glob import glob
import os

from setuptools import find_packages, setup

package_name = 'system_alerts'

setup(
    name=package_name,
    version='0.0.0',
    packages=find_packages(exclude=['test']),
    data_files=[
        ('share/ament_index/resource_index/packages',
            ['resource/' + package_name]),
        ('share/' + package_name, ['package.xml']),
        (os.path.join('share', package_name, 'launch'),
            glob('launch/*.launch.py')),
    ],
    package_data={'': ['py.typed']},
    install_requires=['setuptools', 'nicegui>=2'],
    zip_safe=True,
    maintainer='Americo',
    maintainer_email='test@mail.com',
    description='Publisher/listener API for system alerts over one ROS 2 topic',
    license='GPL-3.0',
    extras_require={
        'test': [
            'pytest',
        ],
    },
    entry_points={
        'console_scripts': [
            'alert_dashboard = system_alerts.nodes.dashboard.dashboard_node:main',
            'alert_broadcaster = system_alerts.nodes.alert_broadcaster.broadcaster_node:main',
        ],
    },
)
