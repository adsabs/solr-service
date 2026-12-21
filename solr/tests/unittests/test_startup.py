import unittest
from unittest.mock import patch


class TestStartup(unittest.TestCase):
    def test_wsgi_serves_status_without_starting_a_server(self):
        with patch('flask.Flask.run') as run, patch('werkzeug.serving.run_simple') as serve:
            from wsgi import application

        run.assert_not_called()
        serve.assert_not_called()
        response = application.test_client().get('/status')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {'app': application.name, 'status': 'online'})
