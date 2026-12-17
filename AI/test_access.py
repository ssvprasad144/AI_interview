from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from .models import InterviewSession

@override_settings(ROOT_URLCONF="AI.urls", SECURE_SSL_REDIRECT=False)
class InterviewAccessTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.user = users.create_user(username="owner", is_staff=True)
        self.mine = InterviewSession.objects.create(user=self.user, interview_type="tech")
        self.other = InterviewSession.objects.create(user=users.create_user(username="other"), interview_type="tech")
        self.client.force_login(self.user)
        session = self.client.session
        session["interview_session_id"] = self.mine.pk
        session.save()

    def test_foreign_session(self):
        for path in ("voice/next/", "voice/hint/", "voice/skip/", "finish/", "submit_code/"):
            response = self.client.post("/"+path, {"session_id": self.other.pk}, content_type="application/json")
            self.assertEqual(response.status_code,404,path)
        self.assertEqual(self.client.get(f"/feedback/{self.other.pk}/").status_code,404)

    def test_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post("/voice/next/",{}).status_code,403)

    def test_save_text(self):
        r = self.client.post("/submit_code/", {"session_id":str(self.mine.pk),"code":"print(1)"}, content_type="application/json")
        self.assertEqual(r.status_code,200)
        self.assertEqual(self.mine.messages.get().message,"print(1)")

    def test_invalid_payload(self):
        self.assertEqual(self.client.post("/voice/next/", data="{", content_type="application/json").status_code,400)

    def test_anonymous_cannot_submit(self):
        self.assertEqual(Client().post("/submit_code/", {}).status_code,302)
