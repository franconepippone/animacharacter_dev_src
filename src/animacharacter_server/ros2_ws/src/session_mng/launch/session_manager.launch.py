from launch import LaunchDescription
from launch_ros.actions import Node

"""
This file handles configuring and launching the session managment subsystem.

Here the following entities are launched:
|-- manager (Node)
|-- connection server (Node + fastapi)

"""



def generate_launch_description():

    session_manager = Node(
        package="session_mng",
        executable="session_mng"
    )

    connection_server = Node(
        package="session_mng",
        executable="connection_listener",
        respawn=True,
        respawn_delay=1.0,
        respawn_max_retries=-1,
    )


    return LaunchDescription([
        session_manager,
        connection_server,
    ])