import unittest
from unittest.mock import Mock, patch
from GenesisInterface import server


class SocketServerTests(unittest.TestCase):
    def test_environment_response_excludes_secrets_and_newlines(self):
        import io
        stream = Mock()
        stream.__enter__ = Mock(return_value=stream)
        stream.__exit__ = Mock(return_value=False)
        stream.readline.side_effect = [b'@%#%@GETENVIRONMENT\n', b'@%#%@CLOSEDOWN\n']
        connection = Mock()
        connection.__enter__ = Mock(return_value=connection)
        connection.__exit__ = Mock(return_value=False)
        connection.makefile.return_value = stream
        listener = Mock()
        listener.accept.return_value = (connection, ('127.0.0.1', 1234))
        with patch.object(server.socket, 'socket', return_value=listener), \
             patch.dict(server.os.environ, {'JOB': 'test', 'STEP': 'bad\nvalue', 'SECRET': 'private'}, clear=True):
            server.serve()
        output = b''.join(call.args[0] for call in stream.write.call_args_list)
        self.assertEqual(output, b'JOB=test\nEND\n')
        listener.close.assert_called_once()

    def test_malformed_request_is_not_forwarded(self):
        import io
        for data in (b'@%#%@COM x' + b'a' * 65536 + b'\n', b'@%#%@COM x', b'@%#%@COM x\x00y\n', b'@%#%@COM x\xff\n', b'@%#%@COM x\ry\n', b'@%#%@CLOSEDOWN extra\n', b'@%#%@com x\n', b'@%#%@COM\n', b'@%#%@AUX  \n'):
            stream = Mock()
            stream.__enter__ = Mock(return_value=stream)
            stream.__exit__ = Mock(return_value=False)
            stream.readline.return_value = data
            connection = Mock()
            connection.__enter__ = Mock(return_value=connection)
            connection.__exit__ = Mock(return_value=False)
            connection.makefile.return_value = stream
            listener = Mock()
            listener.accept.side_effect = [(connection, ('127.0.0.1', 1)), OSError('stop')]
            stdout = io.StringIO()
            with self.subTest(size=len(data)), patch.object(server.socket, 'socket', return_value=listener), \
                 patch.object(server.sys, 'stdout', stdout), self.assertRaisesRegex(OSError, 'stop'):
                server.serve()
            self.assertEqual(stdout.getvalue(), '')
            stream.write.assert_not_called()

    def test_supported_commands_are_forwarded_with_replies(self):
        import io
        stream = Mock()
        stream.__enter__ = Mock(return_value=stream)
        stream.__exit__ = Mock(return_value=False)
        stream.readline.side_effect = [b'@%#%@COM get_units\n', b'@%#%@AUX set_group,group=10\n',
                                       b'@%#%@PAUSE wait\n', b'@%#%@MOUSE p pick\n', b'@%#%@CLOSEDOWN\n']
        connection = Mock()
        connection.__enter__ = Mock(return_value=connection)
        connection.__exit__ = Mock(return_value=False)
        connection.makefile.return_value = stream
        listener = Mock()
        listener.accept.return_value = (connection, ('127.0.0.1', 1))
        stdout = io.StringIO()
        with patch.object(server.socket, 'socket', return_value=listener), patch.object(server.sys, 'stdout', stdout), \
             patch('builtins.input', side_effect=['0'] * 10):
            server.serve()
        self.assertEqual(stdout.getvalue().splitlines(), ['@%#%@COM get_units', '@%#%@AUX set_group,group=10',
                                                           '@%#%@PAUSE wait', '@%#%@MOUSE p pick'])
        self.assertEqual(len(stream.write.call_args_list), 10)

    def test_listener_closed_when_bind_fails(self):
        listener = Mock()
        listener.bind.side_effect = OSError('address in use')
        with patch.object(server.socket, 'socket', return_value=listener):
            with self.assertRaisesRegex(OSError, 'address in use'):
                server.serve()
        listener.close.assert_called_once_with()
        listener.listen.assert_not_called()

    def test_listener_closed_when_listen_fails(self):
        listener = Mock()
        listener.listen.side_effect = OSError('listen failed')
        with patch.object(server.socket, 'socket', return_value=listener):
            with self.assertRaisesRegex(OSError, 'listen failed'):
                server.serve()
        listener.close.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
