import { useEffect } from "react";
import type { CSSProperties } from "react";
import { Link } from "react-router-dom";

import { hasActiveAccessToken } from "../auth/session";

const capabilities = [
  {
    number: "01",
    title: "Weather intelligence",
    description: "See farm weather and forecasts from your saved location, with the context to plan your next day.",
    icon: "↗",
    path: "/weather",
    className: "landing-feature-weather"
  },
  {
    number: "02",
    title: "Crop & soil insights",
    description: "Keep crop details and field context together to support more informed decisions through the season.",
    icon: "⌁",
    path: "/crops",
    className: "landing-feature-crops"
  },
  {
    number: "03",
    title: "Planning that fits your farm",
    description: "Use the farming planner, irrigation guidance, alerts, and crop-health tools in one place.",
    icon: "✳",
    path: "/planner",
    className: "landing-feature-planning"
  },
  {
    number: "04",
    title: "An assistant in your language",
    description: "Ask WeatherGPT in Marathi, Hindi, or English and explore answers grounded in your farm context.",
    icon: "◎",
    path: "/chat",
    className: "landing-feature-assistant"
  }
];

export function LandingPage() {
  const destination = (path: string) => hasActiveAccessToken() ? path : "/register";

  useEffect(() => {
    const sections = document.querySelectorAll<HTMLElement>(".landing-reveal");
    if (!("IntersectionObserver" in window)) {
      sections.forEach((section) => section.classList.add("is-visible"));
      return;
    }

    const observer = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) {
          entry.target.classList.add("is-visible");
          observer.unobserve(entry.target);
        }
      });
    }, { threshold: 0.12 });

    sections.forEach((section) => observer.observe(section));
    return () => observer.disconnect();
  }, []);

  return (
    <main className="landing-page">
      <header className="landing-nav">
        <Link className="landing-brand" to="/" aria-label="WeatherGPT home">
          <span className="landing-brand-mark" aria-hidden="true">w</span>
          <span>WeatherGPT<small>FIELD NOTES FOR BETTER FARMING</small></span>
        </Link>
        <nav aria-label="Main navigation">
          <a href="#platform">The platform</a>
          <a href="#approach">Our approach</a>
        </nav>
        <div className="landing-nav-actions">
          <Link className="landing-login" to="/login">Log in</Link>
          <Link className="landing-nav-cta" to="/register">Get started <span aria-hidden="true">↗</span></Link>
        </div>
      </header>

      <section className="landing-hero">
        <div className="landing-hero-image" role="img" aria-label="Green fields stretching across a sunlit agricultural landscape" />
        <div className="landing-hero-shade" />
        <div className="landing-hero-copy">
          <p className="landing-kicker"><span /> FARMING, WITH A CLEARER FORECAST</p>
          <h1>WEATHER<br /><em>GPT</em></h1>
          <p className="landing-hero-description">Grow with the weather. A little more clarity for every season, with practical farm tools thoughtfully brought together.</p>
          <div className="landing-hero-actions">
            <Link className="landing-button landing-button-light" to="/register">Create your account <span aria-hidden="true">↗</span></Link>
            <a className="landing-text-link" href="#platform">Explore the platform <span aria-hidden="true">↓</span></a>
          </div>
          <p className="landing-hero-note"><span aria-hidden="true">✳</span> Designed around your farm, your location, your language.</p>
        </div>
        <div className="landing-image-caption"><span>FIELD NOTE 01</span><span>Rooted in the rhythm of the land</span></div>
        <div className="landing-orbit" aria-hidden="true"><span>GROW WITH CARE</span><b>✳</b></div>
      </section>

      <section className="landing-intro landing-reveal" id="approach">
        <p className="landing-kicker"><span /> ROOTED IN REAL FARM CONTEXT</p>
        <div className="landing-intro-grid">
          <h2>Good decisions<br />start with <em>good context.</em></h2>
          <div>
            <p>Farming asks you to weigh weather, crops, and timing every day. WeatherGPT brings your farm information and practical tools into one considered workspace.</p>
            <p className="landing-intro-footnote"><span>✳</span> No one-size-fits-all answers. Start with the information you have, and see what is still needed.</p>
          </div>
        </div>
      </section>

      <section className="landing-platform" id="platform">
        <div className="landing-section-heading landing-reveal">
          <div>
            <p className="landing-kicker"><span /> TOOLS FOR THE WHOLE SEASON</p>
            <h2>From the forecast<br />to the <em>field.</em></h2>
          </div>
          <p>One place to understand conditions, keep farm details close, and plan your next step with care.</p>
        </div>
        <div className="landing-features">
          {capabilities.map((feature, index) => (
            <Link className={`landing-feature ${feature.className} landing-reveal`} to={destination(feature.path)} key={feature.number} style={{ "--reveal-order": index } as CSSProperties}>
              <div className="landing-feature-top"><span>{feature.number}</span><span aria-hidden="true">{feature.icon}</span></div>
              <div><h3>{feature.title}</h3><p>{feature.description}</p></div>
              <span className="landing-feature-link">Explore the tools <span aria-hidden="true">↗</span></span>
            </Link>
          ))}
        </div>
      </section>

      <section className="landing-proof landing-reveal">
        <div className="landing-proof-image" role="img" aria-label="Close view of healthy crops growing in a field" />
        <div className="landing-proof-copy">
          <p className="landing-kicker"><span /> CLEAR, NOT COMPLICATED</p>
          <h2>Your farm is unique.<br /><em>Your tools should be, too.</em></h2>
          <p>Save your farm and location to bring weather, crop details, and recommendations into a shared view. When information is missing, WeatherGPT makes that visible—so you can decide what to do next.</p>
          <Link className="landing-button landing-button-dark" to="/register">Make it yours <span aria-hidden="true">↗</span></Link>
        </div>
      </section>

      <footer className="landing-footer">
        <Link className="landing-brand" to="/" aria-label="WeatherGPT home">
          <span className="landing-brand-mark" aria-hidden="true">w</span>
          <span>WeatherGPT<small>GROW WITH CARE</small></span>
        </Link>
        <p>Thoughtful tools for the work of growing.</p>
        <div><Link to="/login">Log in</Link><Link to="/register">Create an account</Link></div>
      </footer>
    </main>
  );
}
