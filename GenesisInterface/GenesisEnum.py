"""
genesis用枚举类型
"""
from enum import Enum, unique


@unique
class GenesisMode(Enum):
    """genesis启动模式"""
    PIPE = '管道'
    SOCKET = '套接字'
    GATEWAY = '网关'

class GenesisRowType(Enum):
    """genesis的行类型"""
    signal = '#fdc74d'
    power_ground = '#dbad00'
    mixed = '#f3e086'
    solder_mask = '#00a57c'
    silk_screen = '#ffffff'
    solder_paste = '#ffffce'
    drill = '#9bb5bf'
    rout = '#d9d9d9'
    document = '#9bdbdb'
