from django.urls import path

from . import views


app_name = "content"

urlpatterns = [
    path("manage/portfolio/", views.admin_portfolio_list, name="admin_portfolio_list"),
    path("manage/portfolio/<int:pk>/edit/", views.portfolio_edit, name="admin_portfolio_edit"),
    path("manage/portfolio/<int:pk>/publish/", views.portfolio_publish, name="admin_portfolio_publish"),
    path("manage/portfolio/<int:pk>/delete/", views.portfolio_delete, name="admin_portfolio_delete"),
    path("manage/blogs/", views.admin_blog_list, name="admin_blog_list"),
    path("manage/blogs/<slug:slug>/edit/", views.blog_edit, name="admin_blog_edit"),
    path("manage/blogs/<slug:slug>/publish/", views.blog_publish, name="admin_blog_publish"),
    path("manage/blogs/<slug:slug>/delete/", views.blog_delete, name="admin_blog_delete"),
    path("manage/reviews/", views.admin_reviews, name="admin_reviews"),
    path("manage/reviews/<int:pk>/edit/", views.review_edit, name="admin_review_edit"),
    path("manage/reviews/<int:pk>/approve/", views.review_approve, name="admin_review_approve"),
    path("manage/reviews/<int:pk>/feature/", views.review_feature, name="admin_review_feature"),
    path("manage/reviews/<int:pk>/delete/", views.review_delete, name="admin_review_delete"),
    path("manage/faqs/", views.admin_faqs, name="admin_faqs"),
    path("manage/faqs/<int:pk>/edit/", views.faq_edit, name="admin_faq_edit"),
    path("manage/faqs/<int:pk>/publish/", views.faq_publish, name="admin_faq_publish"),
    path("manage/faqs/<int:pk>/delete/", views.faq_delete, name="admin_faq_delete"),
    path("manage/settings/", views.site_settings, name="site_settings"),
    path("portfolio/", views.legacy_portfolio_list, name="portfolio_list"),
    path("portfolio/new/", views.portfolio_create, name="portfolio_create"),
    path("portfolio/<int:pk>/", views.legacy_portfolio_detail, name="portfolio_detail"),
    path("portfolio/<int:pk>/document/", views.portfolio_document, name="portfolio_document"),
    path("blogs/", views.legacy_blog_list, name="blog_list"),
    path("blogs/new/", views.blog_create, name="blog_create"),
    path("blogs/<slug:slug>/", views.legacy_blog_detail, name="blog_detail"),
    path("reviews/", views.legacy_review_list, name="review_list"),
    path("reviews/order/<str:order_number>/", views.submit_review, name="submit_review"),
    path("reviews/order/<str:order_number>/learner/", views.writer_feedback, name="writer_feedback"),
    path("manage/reviews/writer-feedback/<int:pk>/edit/", views.writer_feedback_edit, name="admin_writer_feedback_edit"),
    path("manage/reviews/writer-feedback/<int:pk>/delete/", views.writer_feedback_delete, name="admin_writer_feedback_delete"),
    path("faq/", views.legacy_faq_list, name="faq_list"),
]
