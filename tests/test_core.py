from app import create_app
from config import TestingConfig


def make_app():
    app = create_app(TestingConfig)
    return app


def test_homepage_loads():
    app = make_app()
    client = app.test_client()
    response = client.get('/')
    assert response.status_code == 200
    assert b'Smart Complaint' in response.data


def test_register_login_flow():
    app = make_app()
    client = app.test_client()
    response = client.post('/auth/register', data={
        'full_name': 'Test User', 'email': 'test@example.com',
        'password': 'secret123', 'confirm_password': 'secret123'
    }, follow_redirects=True)
    assert response.status_code == 200
    response = client.post('/auth/login', data={'email': 'test@example.com', 'password': 'secret123'}, follow_redirects=True)
    assert b'Welcome' in response.data


def test_level2_chatbot_classification():
    from app.chatbot.engine import classify_text
    result = classify_text('My school fees payment receipt is not reflecting on the student portal and I am worried')
    assert result['category'] in {'Finance', 'ICT'}
    assert result['confidence'] >= 50
    assert result['sentiment'] in {'Negative', 'Very Negative', 'Neutral'}
    assert result['summary']
